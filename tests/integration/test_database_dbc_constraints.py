"""
tests/integration/test_database_dbc_constraints.py
اختبارات التحقق الصارم من قيود الجبر العلائقي على مستوى نواة PostgreSQL (Design by Contract - DbC).
تثبت هذه الاختبارات استحالة قبول أي صف فاسد أو متناقض رياضياً حتى لو أخطأ كود التطبيق،
حيث يُجهض محرك قاعدة البيانات المحاولة فوراً بـ IntegrityError.
"""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal

import pytest
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from nexuscrm.modules.contacts.models import Contact
from nexuscrm.modules.pipeline.models import Deal
from nexuscrm.modules.tickets.models import Ticket, TicketStatus


@pytest.mark.asyncio
async def test_dbc_rejects_won_deal_with_zero_or_negative_value(db_session: AsyncSession) -> None:
    """
    القيد 1 (chk_deals_won_positive_value):
    استحالة إغلاق صفقة رابحة بقيمة صفرية أو سالبة في قلب محرك PostgreSQL.
    """
    contact = Contact(
        name="عميل اختبار التعاقد",
        phone="+201011112222",
        email="dbc_won@nexus.local",
    )
    db_session.add(contact)
    await db_session.flush()

    # محاولة إضافة صفقة رابحة بقيمة صفرية 0.00
    invalid_deal_zero = Deal(
        title="صفقة رابحة وهمية بقيمة صفرية",
        contact_id=contact.id,
        stage="won",
        value=Decimal("0.00"),
        currency="EGP",
        probability=100,
    )
    db_session.add(invalid_deal_zero)
    with pytest.raises(IntegrityError) as exc_info:
        await db_session.flush()

    assert "chk_deals_won_positive_value" in str(exc_info.value), (
        "فشل قيد PostgreSQL في اعتراض صفقة رابحة بقيمة صفرية!"
    )
    await db_session.rollback()


@pytest.mark.asyncio
async def test_dbc_rejects_lost_deal_without_loss_reason(db_session: AsyncSession) -> None:
    """
    القيد 2 (chk_deals_lost_requires_reason):
    استحالة إغلاق صفقة خاسرة بدون توثيق سبب الخسارة (3 أحرف على الأقل).
    """
    contact = Contact(
        name="عميل اختبار سبب الخسارة",
        phone="+201033334444",
        email="dbc_lost@nexus.local",
    )
    db_session.add(contact)
    await db_session.flush()

    # محاولة إضافة صفقة خاسرة بحقل lost_reason فارغ أو مسافات فقط
    invalid_deal_no_reason = Deal(
        title="صفقة خاسرة مجهولة السبب",
        contact_id=contact.id,
        stage="lost",
        value=Decimal("50000.00"),
        lost_reason="   ",
    )
    db_session.add(invalid_deal_no_reason)
    with pytest.raises(IntegrityError) as exc_info:
        await db_session.flush()

    assert "chk_deals_lost_requires_reason" in str(exc_info.value), (
        "فشل قيد PostgreSQL في اعتراض صفقة خاسرة بدون سبب خسارة معتبر!"
    )
    await db_session.rollback()


@pytest.mark.asyncio
async def test_dbc_rejects_pending_ticket_without_paused_timestamp(
    db_session: AsyncSession,
) -> None:
    """
    القيد 3 (chk_tickets_pending_requires_pause_timestamp):
    استحالة تجميد تذكرة دعم دون تسجيل الطابع الزمني لبدء التوقف (منع التجميد الوهمي للـ SLA).
    """
    contact = Contact(
        name="عميل اختبار تجميد التذاكر",
        phone="+201055556666",
        email="dbc_ticket@nexus.local",
    )
    db_session.add(contact)
    await db_session.flush()

    # محاولة وضع التذكرة في حالة pending_customer بدون sla_paused_at
    invalid_pending_ticket = Ticket(
        subject="تذكرة معلقة بدون طابع توقف",
        contact_id=contact.id,
        status="pending_customer",
        priority="medium",
        sla_paused_at=None,
    )
    db_session.add(invalid_pending_ticket)
    with pytest.raises(IntegrityError) as exc_info:
        await db_session.flush()

    assert "chk_tickets_pending_requires_pause_timestamp" in str(exc_info.value), (
        "فشل قيد PostgreSQL في اعتراض تذكرة مجمدة تفتقر إلى طابع زمني للتوقف!"
    )
    await db_session.rollback()


@pytest.mark.asyncio
async def test_dbc_accepts_valid_contract_rows(db_session: AsyncSession) -> None:
    """
    إثبات أن السجلات الممتثلة لعقود الجبر العلائقي تُحفظ بسلاسة ودون أدنى عائق.
    """
    now_utc = datetime.now(UTC)
    contact = Contact(
        name="عميل نظامي ملتزم",
        phone="+201077778888",
        email="dbc_valid@nexus.local",
    )
    db_session.add(contact)
    await db_session.flush()

    valid_won_deal = Deal(
        title="صفقة رابحة قانونية",
        contact_id=contact.id,
        stage="won",
        value=Decimal("75000.00"),
        currency="EGP",
    )
    valid_lost_deal = Deal(
        title="صفقة خاسرة مبررة",
        contact_id=contact.id,
        stage="lost",
        value=Decimal("20000.00"),
        lost_reason="الميزانية غير كافية لدى العميل",
    )
    valid_pending_ticket = Ticket(
        subject="تذكرة بانتظار رد العميل موثقة زمنياً",
        contact_id=contact.id,
        status=TicketStatus.PENDING_CUSTOMER,
        priority="urgent",
        sla_paused_at=now_utc,
    )

    db_session.add_all([valid_won_deal, valid_lost_deal, valid_pending_ticket])
    await db_session.flush()

    assert valid_won_deal.id is not None
    assert valid_lost_deal.id is not None
    assert valid_pending_ticket.id is not None
