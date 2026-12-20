"""
اختبارات وحدة متقدمة لمحرك الـ SLA لساعات العمل الرسمية (ITIL Business Shift)
وتحويل الصفقات الرابحة إلى تذاكر تسليم (Deal-to-SLA Handoff).
"""

from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from nexuscrm.core.events import CustomerEvent, EventTypes
from nexuscrm.core.subscribers import handle_deal_won_onboarding_ticket
from nexuscrm.modules.tickets.models import TicketPriority, TicketStatus
from nexuscrm.modules.tickets.schemas import TicketCreate
from nexuscrm.modules.tickets.services.sla_engine import SLAEngineService


def test_business_sla_wednesday_urgent():
    """
    اختبار سيناريو الوثيقة المرجعية:
    تذكرة طارئة (4 ساعات عمل) فُتحت الأربعاء الساعة 16:00 (04:00 م):
    - الأربعاء يتبقى ساعة واحدة حتى 17:00.
    - يتبقى 3 ساعات عمل تُرحل للخميس صباحاً.
    - الخميس يبدأ 09:00 ص + 3 ساعات = 12:00 ظهر الخميس.
    """
    # 2026-10-14 هو يوم أربعاء (Wednesday)
    wednesday_4pm = datetime(2026, 10, 14, 16, 0, 0, tzinfo=UTC)
    assert wednesday_4pm.weekday() == 2  # Wednesday

    deadline = SLAEngineService.calculate_business_sla_deadline(
        priority=TicketPriority.URGENT,
        from_time=wednesday_4pm,
    )

    expected_thursday_noon = datetime(2026, 10, 15, 12, 0, 0, tzinfo=UTC)
    assert deadline == expected_thursday_noon


def test_business_sla_thursday_urgent_skips_weekend():
    """
    اختبار تخطي عطلة نهاية الأسبوع (الجمعة والسبت):
    تذكرة طارئة فُتحت الخميس الساعة 16:00:
    - الخميس يتبقى ساعة واحدة عمل.
    - الجمعة والسبت عطلة أسبوعية تتوقف الساعة تماماً.
    - تستأنف الأحد 09:00 ص + 3 ساعات = 12:00 ظهر الأحد.
    """
    # 2026-10-15 هو يوم خميس (Thursday)
    thursday_4pm = datetime(2026, 10, 15, 16, 0, 0, tzinfo=UTC)
    assert thursday_4pm.weekday() == 3  # Thursday

    deadline = SLAEngineService.calculate_business_sla_deadline(
        priority=TicketPriority.URGENT,
        from_time=thursday_4pm,
    )

    # 2026-10-18 هو يوم أحد (Sunday)
    expected_sunday_noon = datetime(2026, 10, 18, 12, 0, 0, tzinfo=UTC)
    assert deadline == expected_sunday_noon


def test_business_sla_opened_during_weekend():
    """
    تذكرة فُتحت أثناء عطلة نهاية الأسبوع (الجمعة 15:30):
    - يتم ضبط الساعة لتبدأ تلقائياً الأحد الساعة 09:00 ص.
    - 4 ساعات عمل -> تنتهي الأحد الساعة 13:00 ظهر الأحد.
    """
    # 2026-10-16 هو يوم جمعة (Friday)
    friday_3pm = datetime(2026, 10, 16, 15, 30, 0, tzinfo=UTC)
    assert friday_3pm.weekday() == 4  # Friday

    deadline = SLAEngineService.calculate_business_sla_deadline(
        priority=TicketPriority.URGENT,
        from_time=friday_3pm,
    )

    expected_sunday_1pm = datetime(2026, 10, 18, 13, 0, 0, tzinfo=UTC)
    assert deadline == expected_sunday_1pm


def test_business_sla_outside_working_hours():
    """
    تذكرة فُتحت بعد انتهاء الدوام (الثلاثاء 20:00 ليلاً):
    - تبدأ الأربعاء 09:00 ص.
    - 4 ساعات -> تنتهي الأربعاء 13:00.
    """
    # 2026-10-13 هو يوم ثلاثاء (Tuesday)
    tuesday_night = datetime(2026, 10, 13, 20, 0, 0, tzinfo=UTC)
    deadline = SLAEngineService.calculate_business_sla_deadline(
        priority=TicketPriority.URGENT,
        from_time=tuesday_night,
    )

    expected_wednesday_1pm = datetime(2026, 10, 14, 13, 0, 0, tzinfo=UTC)
    assert deadline == expected_wednesday_1pm


def test_calculate_sla_deadline_backward_compatibility():
    """التحقق من عدم انكسار التوافق الرجعي للساعات التقويمية عند business_hours=False."""
    base = datetime(2026, 10, 13, 10, 0, 0, tzinfo=UTC)
    deadline = SLAEngineService.calculate_sla_deadline(
        TicketPriority.URGENT, from_time=base, business_hours=False
    )
    assert deadline == base + timedelta(hours=4)


def test_sla_extend_deadline_for_pending_pause():
    """
    اختبار تمديد مهلة الـ SLA (Stop-the-Clock) عند تعليق التذكرة (PENDING):
    - تعليق يوم الأربعاء من 10:00 إلى 12:00 (ساعتا عمل = 7200 ثانية).
    - الموعد الأصلي: الخميس 12:00.
    - الموعد الجديد الممتد: الخميس 14:00.
    """
    pause_time = datetime(2026, 10, 14, 10, 0, 0, tzinfo=UTC)
    resume_time = datetime(2026, 10, 14, 12, 0, 0, tzinfo=UTC)
    original_deadline = datetime(2026, 10, 15, 12, 0, 0, tzinfo=UTC)

    new_deadline = SLAEngineService.extend_deadline_for_pending_pause(
        current_deadline=original_deadline,
        pause_time=pause_time,
        resume_time=resume_time,
        business_hours=True,
    )

    expected_deadline = datetime(2026, 10, 15, 14, 0, 0, tzinfo=UTC)
    assert new_deadline == expected_deadline


def test_sla_pending_pause_skips_weekend_and_offhours():
    """
    التحقق من أن التعليق خلال عطلة نهاية الأسبوع لا يمنح تمديداً غير مستحق:
    - تعليق من الخميس 17:00 حتى الأحد 09:00 (خارج الدوام + عطلة الجمعة والسبت).
    - عدد ثواني العمل المنقضية = 0.
    - الموعد النهائي يظل كما هو دون تلاعب أو تبييض.
    """
    thursday_end = datetime(2026, 10, 15, 17, 0, 0, tzinfo=UTC)
    sunday_start = datetime(2026, 10, 18, 9, 0, 0, tzinfo=UTC)
    original_deadline = datetime(2026, 10, 18, 12, 0, 0, tzinfo=UTC)

    new_deadline = SLAEngineService.extend_deadline_for_pending_pause(
        current_deadline=original_deadline,
        pause_time=thursday_end,
        resume_time=sunday_start,
        business_hours=True,
    )

    assert new_deadline == original_deadline


def test_ticket_schema_supports_deal_id():
    """التحقق من دعم مخطط إنشاء وتحديث التذكرة لمعرف الصفقة deal_id."""
    data = TicketCreate(
        contact_id=10,
        subject="تذكرة تسليم نظام",
        priority=TicketPriority.HIGH,
        deal_id=55,
    )
    assert data.deal_id == 55
    assert data.contact_id == 10


@pytest.mark.asyncio
async def test_deal_won_onboarding_ticket_subscriber():
    """
    اختبار مستمع حدث فوز الصفقة (DealWonEvent):
    التحقق من إنشاء تذكرة تسليم وتنفيذ مرتبطة بالصفقة والعميل وبأولوية طارئة للصفقات الكبرى.
    """
    event = CustomerEvent(
        name=EventTypes.DEAL_WON,
        contact_id=42,
        actor_user_id=1,
        payload={
            "deal_id": 99,
            "reference_id": "DL-2026-0099",
            "title": "توريد برمجيات سحابية",
            "value": 75000.0,
            "currency": "SAR",
        },
    )

    mock_db = AsyncMock()
    mock_db.add = MagicMock()
    with patch(
        "nexuscrm.modules.tickets.repository.ticket_repository.get_least_loaded_agent",
        return_value=3,
    ):
        await handle_deal_won_onboarding_ticket(event, db=mock_db)

    # التحقق من إضافة التذكرة لجلسة قاعدة البيانات
    assert mock_db.add.called
    created_ticket = mock_db.add.call_args[0][0]

    assert created_ticket.contact_id == 42
    assert created_ticket.deal_id == 99
    assert "DL-2026-0099" in created_ticket.subject
    assert created_ticket.priority == TicketPriority.URGENT  # قيمة >= 50,000 -> Urgent
    assert created_ticket.status == TicketStatus.OPEN
    assert created_ticket.assigned_to_user_id == 3
    assert created_ticket.sla_deadline is not None
    assert mock_db.commit.called
