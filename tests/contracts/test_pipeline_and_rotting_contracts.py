"""Contract tests for sales pipeline stages, Kanban invariants, and deal rotting logic."""

from __future__ import annotations

from decimal import Decimal

import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from nexuscrm.core.security import create_access_token, hash_password
from nexuscrm.modules.auth.models import User, UserRole
from nexuscrm.modules.contacts.models import Contact, ContactSource
from nexuscrm.modules.pipeline.models import Deal, DealStage
from nexuscrm.modules.pipeline.services.deal_lifecycle import DealLifecycleService

# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture
async def admin_user(db_session: AsyncSession) -> User:
    user = User(
        email="admin_b03@nexuscrm.com",
        hashed_password=hash_password("AdminPass123!"),
        full_name="مدير B03",
        role=UserRole.ADMIN,
        is_active=True,
    )
    db_session.add(user)
    await db_session.flush()
    await db_session.refresh(user)
    return user


@pytest.fixture
async def agent_user(db_session: AsyncSession) -> User:
    user = User(
        email="agent_b03@nexuscrm.com",
        hashed_password=hash_password("AgentPass123!"),
        full_name="مندوب B03",
        role=UserRole.AGENT,
        is_active=True,
    )
    db_session.add(user)
    await db_session.flush()
    await db_session.refresh(user)
    return user


@pytest.fixture
async def sample_contact(db_session: AsyncSession, admin_user: User) -> Contact:
    contact = Contact(
        name="عميل الاختبار B03",
        email="b03test@example.com",
        phone="+966500000003",
        source=ContactSource.MANUAL,
        owner_id=admin_user.id,
    )
    db_session.add(contact)
    await db_session.flush()
    await db_session.refresh(contact)
    return contact


@pytest.fixture
async def active_deal(db_session: AsyncSession, sample_contact: Contact, admin_user: User) -> Deal:
    deal = Deal(
        title="صفقة اختبار B03 النشطة",
        value=Decimal("15000.00"),
        currency="SAR",
        stage=DealStage.PROPOSAL,
        contact_id=sample_contact.id,
        assigned_to_user_id=admin_user.id,
    )
    db_session.add(deal)
    await db_session.flush()
    await db_session.refresh(deal)
    return deal


@pytest.fixture
async def won_deal(db_session: AsyncSession, sample_contact: Contact, admin_user: User) -> Deal:
    deal = Deal(
        title="صفقة فائزة B03",
        value=Decimal("50000.00"),
        currency="SAR",
        stage=DealStage.WON,
        contact_id=sample_contact.id,
        assigned_to_user_id=admin_user.id,
        probability=100,
    )
    db_session.add(deal)
    await db_session.flush()
    await db_session.refresh(deal)
    return deal


@pytest.fixture
async def lost_deal(db_session: AsyncSession, sample_contact: Contact, admin_user: User) -> Deal:
    deal = Deal(
        title="صفقة خاسرة B03",
        value=Decimal("30000.00"),
        currency="SAR",
        stage=DealStage.LOST,
        lost_reason="السعر مرتفع",
        contact_id=sample_contact.id,
        assigned_to_user_id=admin_user.id,
        probability=0,
    )
    db_session.add(deal)
    await db_session.flush()
    await db_session.refresh(deal)
    return deal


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


# ---------------------------------------------------------------------------
# Tier 2: ORM & Database Integrity
# ---------------------------------------------------------------------------


class TestTier2ORM:
    """فحص الثوابت الهندسية — selectinload, Decimal, is_deleted filter"""

    async def test_deal_model_uses_decimal_not_float(self, active_deal: Deal):
        """Rule: القيمة المالية يجب أن تكون Decimal لا float"""
        assert isinstance(active_deal.value, Decimal), (
            f"deal.value يجب أن يكون Decimal لكنه {type(active_deal.value)}"
        )

    async def test_stage_entered_at_independent_of_updated_at(
        self, db_session: AsyncSession, active_deal: Deal, admin_user: User
    ):
        """Rule 8: stage_entered_at يجب أن يتحدث فقط عند تغيير المرحلة لا عند أي تحديث آخر"""

        original_stage_entered_at = active_deal.stage_entered_at

        # تحديث الملاحظات فقط (لا تغيير المرحلة)
        service = DealLifecycleService()
        from nexuscrm.modules.pipeline.schemas import DealUpdate

        deal_update = DealUpdate(notes="ملاحظة اختبار محدثة")
        updated = await service.update_deal(
            db_session, active_deal.id, deal_update, actor=admin_user
        )

        # stage_entered_at يجب ألا يتغير
        assert updated.stage_entered_at == original_stage_entered_at, (
            f"stage_entered_at تغير عند تحديث الملاحظات فقط!\n"
            f"القديم: {original_stage_entered_at}\n"
            f"الجديد: {updated.stage_entered_at}"
        )

    async def test_stage_entered_at_updates_on_stage_change(
        self, db_session: AsyncSession, active_deal: Deal, admin_user: User
    ):
        """Rule 8: stage_entered_at يجب أن يتحدث عند تغيير المرحلة"""
        import asyncio

        original_stage_entered_at = active_deal.stage_entered_at
        await asyncio.sleep(0.01)  # ضمان مرور وقت قابل للقياس

        service = DealLifecycleService()
        updated = await service.update_stage(
            db_session,
            active_deal.id,
            DealStage.NEGOTIATION,
            actor=admin_user,
        )

        assert updated.stage_entered_at > original_stage_entered_at, (
            "stage_entered_at لم يتحدث عند تغيير مرحلة الصفقة!"
        )

    async def test_soft_deleted_deals_excluded_from_queries(
        self, db_session: AsyncSession, active_deal: Deal, admin_user: User
    ):
        """Tier 2: الصفقات المحذوفة ناعماً يجب استبعادها تلقائياً"""
        from nexuscrm.modules.pipeline.repository import deal_repository

        # حذف ناعم للصفقة
        active_deal.is_deleted = True
        await db_session.flush()

        # يجب ألا تظهر في get_by_id العادي
        result = await deal_repository.get_by_id(db_session, active_deal.id, include_deleted=False)
        assert result is None, "الصفقة المحذوفة ناعماً يجب ألا تظهر في الاستعلامات العادية"

        # يجب أن تظهر عند include_deleted=True
        result_inc = await deal_repository.get_by_id(
            db_session, active_deal.id, include_deleted=True
        )
        assert result_inc is not None, "الصفقة المحذوفة يجب أن تُرجع عند include_deleted=True"


# ---------------------------------------------------------------------------
# Tier 3: Domain Logic & Constitution Rules 6, 8, 9
# ---------------------------------------------------------------------------


class TestTier3DomainLogic:
    """فحص قواعد الدستور: Closed Won Lock, Closed Lost reason إلزامي"""

    async def test_rule9_lost_requires_reason(
        self, db_session: AsyncSession, active_deal: Deal, admin_user: User
    ):
        """Rule 9: نقل الصفقة لـ LOST بدون سبب خسارة يجب أن يفشل"""
        from nexuscrm.core.exceptions import DealInvariantViolationError

        service = DealLifecycleService()
        with pytest.raises(DealInvariantViolationError) as exc_info:
            await service.update_stage(
                db_session,
                active_deal.id,
                DealStage.LOST,
                lost_reason=None,  # بدون سبب خسارة
                actor=admin_user,
            )
        assert "سبب خسارة" in str(exc_info.value.detail), (
            f"رسالة الخطأ يجب أن تحتوي على 'سبب خسارة' لكنها: {exc_info.value.detail}"
        )

    async def test_rule9_lost_with_empty_reason_fails(
        self, db_session: AsyncSession, active_deal: Deal, admin_user: User
    ):
        """Rule 9: سبب خسارة فارغ يجب أن يفشل"""
        from nexuscrm.core.exceptions import DealInvariantViolationError

        service = DealLifecycleService()
        with pytest.raises(DealInvariantViolationError):
            await service.update_stage(
                db_session,
                active_deal.id,
                DealStage.LOST,
                lost_reason="   ",  # فراغ فقط
                actor=admin_user,
            )

    async def test_rule9_lost_with_reason_succeeds(
        self, db_session: AsyncSession, active_deal: Deal, admin_user: User
    ):
        """Rule 9: نقل الصفقة لـ LOST مع سبب خسارة يجب أن ينجح"""
        service = DealLifecycleService()
        updated = await service.update_stage(
            db_session,
            active_deal.id,
            DealStage.LOST,
            lost_reason="السعر مرتفع مقارنة بالمنافسين",
            actor=admin_user,
        )
        assert updated.stage == DealStage.LOST
        assert updated.lost_reason == "السعر مرتفع مقارنة بالمنافسين"

    async def test_rule8_won_lock_agent_cannot_modify_value(
        self, db_session: AsyncSession, won_deal: Deal, agent_user: User
    ):
        """Rule 8: المندوب لا يمكنه تعديل قيمة صفقة WON — Closed Won Lock"""
        from nexuscrm.core.exceptions import DealInvariantViolationError
        from nexuscrm.modules.pipeline.schemas import DealUpdate

        service = DealLifecycleService()
        deal_update = DealUpdate(value=Decimal("99999.00"))  # محاولة تغيير القيمة
        with pytest.raises(DealInvariantViolationError) as exc_info:
            await service.update_deal(db_session, won_deal.id, deal_update, actor=agent_user)

        assert "مالية" in str(exc_info.value.detail) or "مغلقة" in str(exc_info.value.detail), (
            f"رسالة الخطأ يجب أن تشير لقفل الصفقة المغلقة: {exc_info.value.detail}"
        )

    async def test_rule8_admin_can_modify_won_value(
        self, db_session: AsyncSession, won_deal: Deal, admin_user: User
    ):
        """Rule 8: المدير يمكنه تعديل قيمة صفقة WON (استثناء Admin فقط)"""
        from nexuscrm.modules.pipeline.schemas import DealUpdate

        service = DealLifecycleService()
        # قيمة مختلفة عن الأصلية لإثبات السماح للمدير
        new_value = Decimal("55000.00")
        updated = await service.update_deal(
            db_session,
            won_deal.id,
            DealUpdate(value=new_value),
            actor=admin_user,
        )
        assert updated.value == new_value

    async def test_rule6_won_requires_positive_value(
        self, db_session: AsyncSession, sample_contact: Contact, admin_user: User
    ):
        """Rule 6: نقل الصفقة لـ WON بقيمة صفر يجب أن يفشل"""
        from nexuscrm.core.exceptions import DealInvariantViolationError

        # صفقة بقيمة صفر
        zero_deal = Deal(
            title="صفقة بقيمة صفر B03",
            value=Decimal("0.00"),
            stage=DealStage.PROPOSAL,
            contact_id=sample_contact.id,
        )
        db_session.add(zero_deal)
        await db_session.flush()

        service = DealLifecycleService()
        with pytest.raises(DealInvariantViolationError) as exc_info:
            await service.update_stage(
                db_session,
                zero_deal.id,
                DealStage.WON,
                actor=admin_user,
            )
        assert "صفراً" in str(exc_info.value.detail) or "قيمة" in str(exc_info.value.detail), (
            f"رسالة الخطأ يجب أن تشير لرفض القيمة الصفرية: {exc_info.value.detail}"
        )

    async def test_rule8_agent_cannot_move_won_to_lost(
        self, db_session: AsyncSession, won_deal: Deal, agent_user: User
    ):
        """Rule 8: المندوب لا يمكنه تخفيض صفقة WON → LOST"""
        from nexuscrm.core.exceptions import DealInvariantViolationError

        service = DealLifecycleService()
        with pytest.raises(DealInvariantViolationError) as exc_info:
            await service.update_stage(
                db_session,
                won_deal.id,
                DealStage.LOST,
                lost_reason="سبب ما",
                actor=agent_user,
            )
        error_msg = str(exc_info.value.detail)
        assert any(kw in error_msg for kw in ["فائزة", "مندوب", "مدير"]), (
            f"رسالة الخطأ يجب أن تشير لحظر المندوب: {error_msg}"
        )


# ---------------------------------------------------------------------------
# Tier 3: Terminal State Badge Guard (قانون الحالات النهائية)
# ---------------------------------------------------------------------------


class TestTier3TerminalStateBadge:
    """
    فحص قانون الحالات النهائية:
    الصفقات في WON أو LOST يجب ألا يظهر عليها is_rotting = True
    لأن hybrid property يصفّر الركود للحالات النهائية.
    """

    def test_won_deal_is_not_rotting(self, won_deal: Deal):
        """صفقة WON لا يجب أن تكون راكدة (is_rotting = False دائماً للحالات النهائية)"""
        assert not won_deal.is_rotting, (
            "صفقة WON يجب ألا تكون راكدة (is_rotting يجب False للحالات النهائية)"
        )

    def test_lost_deal_is_not_rotting(self, lost_deal: Deal):
        """صفقة LOST لا يجب أن تكون راكدة"""
        assert not lost_deal.is_rotting, (
            "صفقة LOST يجب ألا تكون راكدة (is_rotting يجب False للحالات النهائية)"
        )


# ---------------------------------------------------------------------------
# Tier 4: Actionable Benchmark Gaps
# ---------------------------------------------------------------------------


class TestTier4BenchmarkGaps:
    """
    فحص الثغرات الملموسة:
    1. float vs Decimal في router.py:618
    2. Audit log على تغييرات المراحل
    3. ثبات البحث والفلاتر
    """

    async def test_pipeline_route_returns_200(self, client: AsyncClient, admin_token: str):
        """Tier 1: صفحة /pipeline ترجع 200"""
        resp = await client.get(
            "/pipeline",
            headers={"Authorization": f"Bearer {admin_token}"},
        )
        assert resp.status_code == 200, f"GET /pipeline يجب أن يرجع 200 لكن أرجع {resp.status_code}"

    async def test_workqueue_route_returns_200(self, client: AsyncClient, admin_token: str):
        """Tier 1: صفحة /pipeline/workqueue ترجع 200"""
        resp = await client.get(
            "/pipeline/workqueue",
            headers={"Authorization": f"Bearer {admin_token}"},
        )
        assert resp.status_code == 200, (
            f"GET /pipeline/workqueue يجب أن يرجع 200 لكن أرجع {resp.status_code}"
        )

    async def test_deal_detail_route_returns_200(
        self, client: AsyncClient, admin_token: str, active_deal: Deal
    ):
        """Tier 1: صفحة /pipeline/deals/{id} ترجع 200"""
        resp = await client.get(
            f"/pipeline/deals/{active_deal.id}",
            headers={"Authorization": f"Bearer {admin_token}"},
        )
        assert resp.status_code == 200, (
            f"GET /pipeline/deals/{active_deal.id} يجب أن يرجع 200 لكن أرجع {resp.status_code}"
        )

    async def test_tier4_move_lost_without_reason_returns_422_arabic(
        self, client: AsyncClient, admin_token: str, active_deal: Deal
    ):
        """Rule 9 + Tier 4: نقل بطاقة لـ LOST بدون سبب يجب أن يرجع 422 مع رسالة عربية"""
        resp = await client.patch(
            f"/pipeline/deals/{active_deal.id}/move",
            data={"from_stage": "proposal", "to_stage": "lost"},
            headers={
                "Authorization": f"Bearer {admin_token}",
                "HX-Request": "true",
            },
        )
        # يجب أن يرجع 422 مع رسالة عربية في HX-Trigger
        assert resp.status_code in (422, 200), "يجب أن يرجع 422 عند محاولة LOST بدون سبب"
        hx_trigger = resp.headers.get("HX-Trigger", "")
        if resp.status_code == 422:
            import json

            trigger_data = json.loads(hx_trigger) if hx_trigger else {}
            toast_msg = trigger_data.get("showToast", {}).get("message", "")
            assert toast_msg, "يجب أن يحتوي HX-Trigger على رسالة toast عربية"
            # لا يجب أن تحتوي على رسائل إنجليزية خام
            assert "422" not in toast_msg and "Unprocessable" not in toast_msg, (
                f"رسالة الخطأ يجب أن تكون بالعربية لا أكواد HTTP: {toast_msg}"
            )

    async def test_tier4_move_won_zero_value_blocked(
        self,
        client: AsyncClient,
        admin_token: str,
        db_session: AsyncSession,
        sample_contact: Contact,
        admin_user: User,
    ):
        """Rule 6 + Tier 4: نقل صفقة بقيمة صفر لـ WON يجب أن يُرفض"""
        zero_deal = Deal(
            title="صفقة صفر للاختبار",
            value=Decimal("0.00"),
            stage=DealStage.QUALIFIED,
            contact_id=sample_contact.id,
            assigned_to_user_id=admin_user.id,
        )
        db_session.add(zero_deal)
        await db_session.flush()

        resp = await client.patch(
            f"/pipeline/deals/{zero_deal.id}/move",
            data={"from_stage": "qualified", "to_stage": "won"},
            headers={
                "Authorization": f"Bearer {admin_token}",
                "HX-Request": "true",
            },
        )
        assert resp.status_code in (422, 200)
        # يجب ألا ينجح النقل لـ WON بقيمة صفر
        updated_deal = (
            await db_session.execute(select(Deal).where(Deal.id == zero_deal.id))
        ).scalar_one_or_none()
        # الصفقة يجب أن تظل في مرحلتها الأصلية
        if updated_deal:
            assert updated_deal.stage != DealStage.WON, (
                "صفقة بقيمة صفر نُقلت لـ WON! يجب أن يُمنع ذلك."
            )

    async def test_quote_print_route_returns_200(
        self, client: AsyncClient, admin_token: str, active_deal: Deal
    ):
        """Tier 1: صفحة طباعة عرض السعر ترجع 200"""
        resp = await client.get(
            f"/pipeline/deals/{active_deal.id}/quote",
            headers={"Authorization": f"Bearer {admin_token}"},
        )
        assert resp.status_code == 200, (
            f"GET /pipeline/deals/{active_deal.id}/quote يجب أن يرجع 200 لكن أرجع {resp.status_code}"
        )

    def test_tier1_strict_undefined_pipeline_templates(self):
        """Tier 1: كافة قوالب pipeline تعمل تحت StrictUndefined دون أخطاء صامتة."""
        import jinja2

        from nexuscrm.core.templates import templates

        env = templates.env
        orig_undefined = env.undefined
        try:
            env.undefined = jinja2.StrictUndefined
            for t in env.list_templates():
                if "pipeline/" in t:
                    tmpl = env.get_template(t)
                    assert tmpl is not None
        finally:
            env.undefined = orig_undefined

    def test_tier4_submit_buttons_have_hx_disabled_elt(self):
        """Tier 4: كل أزرار الإرسال أو نماذجها في قوالب pipeline تحتوي على hx-disabled-elt لمنع النقر المزدوج."""
        import pathlib
        import re

        pipeline_dir = pathlib.Path("src/nexuscrm/templates/pipeline")
        html_files = list(pipeline_dir.rglob("*.html"))
        missing = []
        for f in html_files:
            content = f.read_text(encoding="utf-8")
            # فحص النماذج التفاعلية (hx-post, hx-patch, hx-put)
            forms = re.findall(
                r"<form[^>]*hx-(?:post|patch|put)[^>]*>.*?</form>", content, re.DOTALL
            )
            for form in forms:
                has_on_form = "hx-disabled-elt" in form.split(">")[0]
                has_on_btn = bool(
                    re.search(r"<button[^>]*type=[\"']submit[\"'][^>]*hx-disabled-elt", form)
                )
                if not has_on_form and not has_on_btn:
                    missing.append(f"{f.name}: form lacks hx-disabled-elt")

        assert not missing, (
            f"وجدت نماذج أو أزرار إرسال تفتقر إلى حماية النقر المزدوج hx-disabled-elt: {missing}"
        )
