from datetime import UTC, datetime, timedelta

from nexuscrm.modules.tickets.models import Ticket, TicketPriority, TicketStatus
from nexuscrm.modules.tickets.service import TicketService


def test_calculate_sla_deadline_urgent():
    base = datetime(2026, 10, 13, 10, 0, 0, tzinfo=UTC)
    deadline = TicketService.calculate_sla_deadline(TicketPriority.URGENT, from_time=base)
    assert deadline == base + timedelta(hours=4)


def test_calculate_sla_deadline_high():
    base = datetime(2026, 10, 13, 10, 0, 0, tzinfo=UTC)
    deadline = TicketService.calculate_sla_deadline(TicketPriority.HIGH, from_time=base)
    assert deadline == base + timedelta(hours=24)


def test_calculate_sla_deadline_medium():
    base = datetime(2026, 10, 13, 10, 0, 0, tzinfo=UTC)
    deadline = TicketService.calculate_sla_deadline(TicketPriority.MEDIUM, from_time=base)
    assert deadline == base + timedelta(hours=48)


def test_calculate_sla_deadline_low():
    base = datetime(2026, 10, 13, 10, 0, 0, tzinfo=UTC)
    deadline = TicketService.calculate_sla_deadline(TicketPriority.LOW, from_time=base)
    assert deadline == base + timedelta(hours=72)


def test_get_sla_status_closed_ticket():
    ticket = Ticket(
        subject="مشكلة اتصال",
        status=TicketStatus.CLOSED,
        priority=TicketPriority.URGENT,
        sla_deadline=datetime.now(UTC) - timedelta(hours=10),
    )
    status_info = TicketService.get_sla_status(ticket)
    assert status_info["is_overdue"] is False
    assert status_info["label"] == "مغلقة"


def test_get_sla_status_resolved_ticket():
    ticket = Ticket(
        subject="تحديث بريد",
        status=TicketStatus.RESOLVED,
        priority=TicketPriority.HIGH,
        sla_deadline=datetime.now(UTC) - timedelta(hours=5),
    )
    status_info = TicketService.get_sla_status(ticket)
    assert status_info["is_overdue"] is False
    assert status_info["label"] == "تم الحل"


def test_get_sla_status_without_deadline():
    ticket = Ticket(
        subject="استفسار عام",
        status=TicketStatus.OPEN,
        priority=TicketPriority.MEDIUM,
        sla_deadline=None,
    )
    status_info = TicketService.get_sla_status(ticket)
    assert status_info["is_overdue"] is False
    assert status_info["label"] == "بدون مهلة"


def test_get_sla_status_overdue():
    ticket = Ticket(
        subject="عطل في الخادم",
        status=TicketStatus.OPEN,
        priority=TicketPriority.URGENT,
        sla_deadline=datetime.now(UTC) - timedelta(hours=2, minutes=30),
    )
    status_info = TicketService.get_sla_status(ticket)
    assert status_info["is_overdue"] is True
    assert "متأخرة بـ" in status_info["text"]
    assert "badge-error" in status_info["badge"]


def test_get_sla_status_active_within_deadline():
    ticket = Ticket(
        subject="طلب استرجاع",
        status=TicketStatus.IN_PROGRESS,
        priority=TicketPriority.MEDIUM,
        sla_deadline=datetime.now(UTC) + timedelta(hours=12, minutes=15),
    )
    status_info = TicketService.get_sla_status(ticket)
    assert status_info["is_overdue"] is False
    assert "متبقي" in status_info["text"]


def test_get_sla_status_naive_datetime_normalization():
    # التحقق من أن الدوال تتعامل بأمان مع التواريخ غير المحددة لمنطقة زمنية (Naive) دون إلقاء استثناء
    naive_deadline = datetime.now() + timedelta(hours=5)
    ticket = Ticket(
        subject="اختبار التوافق الزمني",
        status=TicketStatus.OPEN,
        priority=TicketPriority.LOW,
        sla_deadline=naive_deadline,
    )
    status_info = TicketService.get_sla_status(ticket)
    assert status_info["is_overdue"] is False
    assert "متبقي" in status_info["text"]
