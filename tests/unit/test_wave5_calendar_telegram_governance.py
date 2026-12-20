"""
اختبارات الوحدة للموجة الخامسة (Wave 5: Operational Field Channels & Root Governance):
1. التحقق من توليد خلاصات التقويم iCalendar (RFC 5545).
2. التحقق من أمان رمز الاشتراك (Calendar Token Authentication).
3. التحقق من تنفيذ إجراء تيليجرام (Telegram Action & Context Interpolation).
4. التحقق من حوكمة الحذف النهائي واشتراط صلاحية الجذر (Hard Purge Root Governance).
5. التحقق من مهمة موجز الصباح اليومي (Zero-Inbox Morning Cockpit Digest).
"""

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import HTTPException

from nexuscrm.core.dependencies import require_root
from nexuscrm.modules.auth.models import User, UserRole
from nexuscrm.modules.calendar.service import (
    CalendarFeedService,
    escape_ics_text,
    format_ics_datetime,
    generate_calendar_token,
)
from nexuscrm.modules.contacts.models import Contact
from nexuscrm.modules.pipeline.models import Deal
from nexuscrm.modules.tickets.models import Ticket, TicketPriority, TicketStatus
from nexuscrm.modules.workflows.actions_executor import WorkflowExternalActions
from nexuscrm.workers.tasks import send_daily_morning_digest_task


def test_calendar_token_generation():
    """التحقق من أن توليد رمز التقويم ثابت لنفس المستخدم ومختلف لمستخدم آخر."""
    token1 = generate_calendar_token(1, "admin@nexuscrm.com")
    token2 = generate_calendar_token(1, "admin@nexuscrm.com")
    token_diff = generate_calendar_token(2, "agent@nexuscrm.com")

    assert len(token1) == 32
    assert token1 == token2
    assert token1 != token_diff


def test_ics_formatting_and_escaping():
    """التحقق من تنسيق التاريخ والهروب من الرموز الخاصة وفق معيار RFC 5545."""
    dt = datetime(2026, 11, 4, 15, 30, 0, tzinfo=UTC)
    formatted = format_ics_datetime(dt)
    assert formatted == "20261104T153000Z"

    raw_text = "اجتماع, مع شركة س; ص\nمتابعة العرض"
    escaped = escape_ics_text(raw_text)
    assert "\\," in escaped
    assert "\\;" in escaped
    assert "\\n" in escaped


@pytest.mark.asyncio
async def test_calendar_feed_service_generation():
    """التحقق من توليد محتوى iCalendar كامل مع أحداث الصفقات وتذاكر الـ SLA."""
    service = CalendarFeedService()

    user = User(
        id=1,
        email="test@nexuscrm.com",
        full_name="المختبر التجريبي",
        role=UserRole.ADMIN,
    )

    contact = Contact(id=10, name="أحمد محمود", company="شركة الفجر")
    deal = Deal(
        id=101,
        title="توريد خوادم سحابية",
        value=Decimal("50000.00"),
        currency="SAR",
        next_action_at=datetime(2026, 11, 5, 10, 0, 0),
        contact=contact,
        assigned_to_user_id=1,
    )
    deal.reference_id = "DL-2026-0101"

    ticket = Ticket(
        id=202,
        subject="عطل في الربط الشبكي",
        priority=TicketPriority.URGENT,
        status=TicketStatus.OPEN,
        sla_deadline=datetime(2026, 11, 5, 12, 0, 0),
        contact=contact,
        assigned_to_user_id=1,
    )

    db_mock = AsyncMock()
    # المحاكاة لجلب الصفقات والتذاكر
    deals_res = MagicMock()
    deals_res.scalars.return_value.all.return_value = [deal]

    tickets_res = MagicMock()
    tickets_res.scalars.return_value.all.return_value = [ticket]

    db_mock.execute.side_effect = [deals_res, tickets_res]

    ics_content = await service.generate_ics_feed(db_mock, user)

    assert "BEGIN:VCALENDAR" in ics_content
    assert "VERSION:2.0" in ics_content
    assert "PRODID:-//Mutabi//Enterprise Activity Calendar//AR" in ics_content
    assert "BEGIN:VEVENT" in ics_content
    assert "DL-2026-0101" in ics_content
    assert "توريد خوادم سحابية" in ics_content
    assert "عطل في الربط الشبكي" in ics_content
    assert "END:VCALENDAR" in ics_content


@pytest.mark.asyncio
async def test_telegram_action_execution_dry_run():
    """التحقق من تنفيذ إجراء تيليجرام التلقائي في وضع المحاكاة واستبدال المتغيرات."""
    node_data = {
        "chat_id": "-100123456789",
        "message": "صفقة جديدة للعميل {{contact.name}} بقيمة {{deal.value}} ريال.",
    }
    context = {
        "test_mode": True,
        "contact": {"name": "سارة الخالد"},
        "deal": {"value": "25,000"},
    }

    result = await WorkflowExternalActions.execute_send_telegram(
        node_data=node_data,
        context=context,
        interpolate_fn=lambda text, ctx: text.replace("{{contact.name}}", "سارة الخالد").replace(
            "{{deal.value}}", "25,000"
        ),
    )

    assert result["action"] == "send_telegram"
    assert result["sent"] is True
    assert result["mode"] == "dry_run"
    assert "سارة الخالد" in result["preview"]
    assert "25,000" in result["preview"]


@pytest.mark.asyncio
async def test_require_root_governance():
    """التحقق من أن صلاحية الجذر (UserRole.ROOT) إلزامية لتنفيذ الحذف النهائي."""
    admin_user = User(id=5, email="admin2@nexuscrm.com", role=UserRole.ADMIN)
    agent_user = User(id=6, email="agent2@nexuscrm.com", role=UserRole.AGENT)
    root_user = User(id=7, email="root@nexuscrm.com", role=UserRole.ROOT)

    # 1. المشرف العادي يتم رفضه بـ 403
    with pytest.raises(HTTPException) as exc1:
        await require_root(current_user=admin_user)
    assert exc1.value.status_code == 403

    # 2. الموظف العادي يتم رفضه بـ 403
    with pytest.raises(HTTPException) as exc2:
        await require_root(current_user=agent_user)
    assert exc2.value.status_code == 403

    # 3. مستخدم الجذر يُقبل بنجاح
    approved_user = await require_root(current_user=root_user)
    assert approved_user.role == UserRole.ROOT


@pytest.mark.asyncio
async def test_send_daily_morning_digest_task():
    """التحقق من عمل مهمة موجز الصباح وتجميع المتابعات والتذاكر الحرجة."""
    mock_session = AsyncMock()

    deal = Deal(
        id=1,
        title="عقد توريد رئيسي",
        next_action_at=datetime.now(),
        contact=Contact(name="سعد الشهري"),
    )
    deal.reference_id = "DL-2026-0001"

    critical_ticket = Ticket(
        id=5,
        subject="خادم معطل",
        priority=TicketPriority.URGENT,
        status=TicketStatus.OPEN,
        sla_deadline=datetime.now() + timedelta(minutes=45),
        contact=Contact(name="فهد السالم"),
    )

    with (
        patch(
            "nexuscrm.modules.pipeline.service.deal_service.get_morning_cockpit_deals",
            new=AsyncMock(return_value={"due_followups": [deal], "rotting_deals": []}),
        ),
        patch(
            "nexuscrm.modules.tickets.repository.ticket_repository.get_critical_sla_tickets",
            new=AsyncMock(return_value=[critical_ticket]),
        ),
    ):
        ctx = {"session_factory": MagicMock(return_value=mock_session)}
        # جعل session context manager
        mock_session.__aenter__.return_value = mock_session
        mock_session.__aexit__.return_value = None

        res = await send_daily_morning_digest_task(ctx)

        assert res["status"] == "success"
        assert res["due_followups_count"] == 1
        assert res["rotting_deals_count"] == 0
        assert res["critical_tickets_count"] == 1
