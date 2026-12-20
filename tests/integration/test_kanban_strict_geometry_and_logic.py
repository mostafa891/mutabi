"""
اختبارات تكاملية للتحقق من هندسة الكانبان الصارمة وقواعد الأعمال (Phase 1):
1. التحقق من أبعاد الأعمدة والبطاقات وهندسة الـ Viewport في قالب الكانبان.
2. التحقق من منع نقل الصفقة بقيمة 0 إلى WON وإرجاع كود 422 والتوست المناسب.
3. التحقق من توثيق سبب الخسارة (lost_reason) عند النقل إلى LOST.
4. التحقق من قاعدة الترقية الصاعدة (Monotonic Progression): عدم تخفيض مرحلة العميل WON إلى LOST تلقائياً.
5. التحقق من مؤشر ركود الصفقات (Deal Rotting ⏳).
"""

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from nexuscrm.core.config import settings
from nexuscrm.core.security import create_access_token
from nexuscrm.modules.auth.models import User
from nexuscrm.modules.contacts.models import Contact, ContactStage
from nexuscrm.modules.pipeline.models import Deal


@pytest.fixture
def auth_client(client: AsyncClient, test_user: User) -> AsyncClient:
    """تجهيز عميل مصادق يحمل HttpOnly Cookie لمستخدم مسجل."""
    token = create_access_token(subject=test_user.id)
    client.cookies.set(settings.COOKIE_NAME, token)
    return client


async def test_kanban_strict_geometry_rendering(auth_client: AsyncClient, db_session: AsyncSession):
    """التحقق من أن صفحة الكانبان تحتوي على الأبعاد الصارمة (280px / 62px / 38px) ومودال سبب الخسارة."""
    response = await auth_client.get("/pipeline")
    assert response.status_code == 200
    html = response.text

    # 1. إطار اللوحة الخارجي محكوم بالارتفاع ولا يسمح بالتمرير العمودي للصفحة
    assert "overflow-hidden" in html
    assert "h-[calc(100vh-" in html

    # 2. أبعاد العمود ثابتة 280px مع رأس 62px وتمدد رأسي كامل
    assert "w-[280px]" in html
    assert "h-[62px]" in html

    # 3. وجود نافذة سبب خسارة الصفقة
    assert 'id="lost_deal_reason_modal"' in html
    assert "السعر مرتفع" in html
    assert "ذهب لمنافس" in html
    assert "تأجل المشروع" in html
    assert "العميل لا يرد" in html


async def test_zero_value_deal_cannot_move_to_won(
    auth_client: AsyncClient, db_session: AsyncSession
):
    """قاعدة عمل (Rich Domain Invariant): منع إغلاق صفقة بقيمة صفرية كرابحة وإرجاع 422 وتوست."""
    # إنشاء عميل وصفقة بقيمة 0
    contact = Contact(
        name="عميل تجربة القيمة", email="zero_val@example.com", stage=ContactStage.LEAD
    )
    db_session.add(contact)
    await db_session.commit()
    await db_session.refresh(contact)

    deal = Deal(
        title="صفقة بدون قيمة مالية",
        value=Decimal("0.00"),
        stage=ContactStage.PROPOSAL,
        contact_id=contact.id,
    )
    db_session.add(deal)
    await db_session.commit()
    await db_session.refresh(deal)

    # محاولة نقلها إلى WON
    response = await auth_client.patch(
        f"/pipeline/deals/{deal.id}/move",
        data={"from_stage": "proposal", "to_stage": "won"},
        headers={"HX-Request": "true"},
    )

    assert response.status_code == 422
    assert "HX-Trigger" in response.headers
    import json

    trigger_data = json.loads(response.headers["HX-Trigger"])
    assert trigger_data["showToast"]["type"] == "error"
    assert "وقيمتها 0" in trigger_data["showToast"]["message"]

    # التأكد من أن الصفقة لم تنتقل في قاعدة البيانات
    refreshed_deal = await db_session.get(Deal, deal.id)
    assert refreshed_deal.stage == ContactStage.PROPOSAL


async def test_moving_deal_to_lost_records_lost_reason(
    auth_client: AsyncClient, db_session: AsyncSession
):
    """التحقق من توثيق سبب الخسارة عند نقل الصفقة إلى LOST."""
    contact = Contact(
        name="شركة التقنية الخاسرة", email="lost_co@example.com", stage=ContactStage.LEAD
    )
    db_session.add(contact)
    await db_session.commit()
    await db_session.refresh(contact)

    deal = Deal(
        title="صفقة تطوير البنية التحتية",
        value=Decimal("80000.00"),
        stage=ContactStage.NEGOTIATION,
        contact_id=contact.id,
    )
    db_session.add(deal)
    await db_session.commit()
    await db_session.refresh(deal)

    # نقل الصفقة إلى LOST مع سبب الخسارة
    response = await auth_client.patch(
        f"/pipeline/deals/{deal.id}/move",
        data={
            "from_stage": "negotiation",
            "to_stage": "lost",
            "lost_reason": "ذهب لمنافس",
        },
        headers={"HX-Request": "true"},
    )
    assert response.status_code == 200

    # التحقق من قاعدة البيانات
    stmt = select(Deal).where(Deal.id == deal.id)
    result = await db_session.execute(stmt)
    updated_deal = result.scalar_one()

    assert updated_deal.stage == ContactStage.LOST
    assert updated_deal.lost_reason == "ذهب لمنافس"
    assert updated_deal.probability == 0


async def test_monotonic_contact_stage_progression(
    auth_client: AsyncClient, db_session: AsyncSession
):
    """قاعدة الترقية الصاعدة (Monotonic Progression): عدم خفض عميل WON إلى LOST تلقائياً."""
    contact = Contact(
        name="عميل استراتيجي رابح", email="won_vip@example.com", stage=ContactStage.LEAD
    )
    db_session.add(contact)
    await db_session.commit()
    await db_session.refresh(contact)

    # 1. إنشاء الصفقة الأولى وترقيتها لـ WON
    deal1 = Deal(
        title="عقد توريد رئيسي",
        value=Decimal("150000.00"),
        stage=ContactStage.NEGOTIATION,
        contact_id=contact.id,
    )
    db_session.add(deal1)
    await db_session.commit()
    await db_session.refresh(deal1)

    # نقل deal1 إلى WON
    await auth_client.patch(
        f"/pipeline/deals/{deal1.id}/move",
        data={"from_stage": "negotiation", "to_stage": "won"},
        headers={"HX-Request": "true"},
    )

    # العميل أصبح WON
    refreshed_contact = await db_session.get(Contact, contact.id)
    assert refreshed_contact.stage == ContactStage.WON

    # 2. إنشاء صفقة ثانية للعميل نفسه وخسارتها
    deal2 = Deal(
        title="خدمة إضافية فرعية",
        value=Decimal("5000.00"),
        stage=ContactStage.PROPOSAL,
        contact_id=contact.id,
    )
    db_session.add(deal2)
    await db_session.commit()
    await db_session.refresh(deal2)

    # نقل deal2 إلى LOST
    await auth_client.patch(
        f"/pipeline/deals/{deal2.id}/move",
        data={"from_stage": "proposal", "to_stage": "lost", "lost_reason": "السعر مرتفع"},
        headers={"HX-Request": "true"},
    )

    # العميل يجب أن يظل WON ولا يُخفض إلى LOST
    refreshed_contact = await db_session.get(Contact, contact.id)
    assert refreshed_contact.stage == ContactStage.WON


async def test_deal_rotting_indicator_display(auth_client: AsyncClient, db_session: AsyncSession):
    """التحقق من ظهور شارة ركود الصفقة (Deal Rotting ⏳ Xd) إذا كانت راكدة أكثر من 7 أيام."""
    contact = Contact(
        name="عميل الصفقة الراكدة", email="stale_client@example.com", stage=ContactStage.LEAD
    )
    db_session.add(contact)
    await db_session.commit()
    await db_session.refresh(contact)

    # صفقة تم تعديلها قبل 9 أيام (نحدث التاريخ مباشرة في قاعدة البيانات لتخطي server_default)
    ten_days_ago = datetime.now(UTC) - timedelta(days=9)
    deal = Deal(
        title="صفقة راكدة في التفاوض",
        value=Decimal("25000.00"),
        stage=ContactStage.NEGOTIATION,
        contact_id=contact.id,
    )
    db_session.add(deal)
    await db_session.commit()
    await db_session.refresh(deal)

    from sqlalchemy import update

    await db_session.execute(update(Deal).where(Deal.id == deal.id).values(updated_at=ten_days_ago))
    await db_session.commit()

    # جلب قالب الكانبان والتأكد من ظهور الشارة
    response = await auth_client.get("/pipeline", headers={"HX-Request": "true"})
    assert response.status_code == 200
    assert "صفقة راكدة في التفاوض" in response.text
    # الشارة تعرض الأيام بلاحقة مترجمة (عربي: "يوم" / إنجليزي: "days") بدل اللاحقة الإنجليزية الثابتة "d"
    assert any(f"{d} يوم" in response.text or f"{d} days" in response.text for d in (8, 9, 10))
