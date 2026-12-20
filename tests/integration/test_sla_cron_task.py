"""
tests/integration/test_sla_cron_task.py
اختبارات تكاملية لمهمة فحص المواعيد النهائية للـ SLA الدورية في الخلفية (check_sla_deadlines_task).
تتحقق بصرامة من:
1. تصعيد التذاكر المتأخرة النشطة ووسمها بـ is_sla_breached = True وإضافة تعليق داخلي آلي.
2. حتمية عدم التكرار (Idempotency): عند تشغيل المهمة مرتين متتاليتين لا يُعاد الخرق ولا تُضاف تعليقات مكررة.
3. احترام التوقف المؤقت لساعة الـ SLA في حالة انتظار العميل (TicketStatus.PENDING_CUSTOMER مع sla_paused_at).
4. استبعاد التذاكر المحلولة والمغلقة (RESOLVED, CLOSED).
5. استبعاد التذاكر المحذوفة ناعماً (is_deleted = True).
"""

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from nexuscrm.modules.auth.models import User
from nexuscrm.modules.contacts.models import Contact, ContactSource, ContactStage
from nexuscrm.modules.tickets.models import (
    Ticket,
    TicketComment,
    TicketPriority,
    TicketStatus,
)
from nexuscrm.workers.tasks import check_sla_deadlines_task


@pytest.fixture
async def sample_contact(db_session: AsyncSession) -> Contact:
    """تجهيز جهة اتصال للاختبار."""
    contact = Contact(
        name="عميل اختبار SLA",
        phone="+966500112233",
        email="sla_client@example.com",
        stage=ContactStage.LEAD,
        source=ContactSource.WEBSITE,
    )
    db_session.add(contact)
    await db_session.commit()
    await db_session.refresh(contact)
    return contact


@pytest.mark.asyncio
async def test_sla_task_escalates_overdue_active_tickets(
    db_session: AsyncSession,
    sample_contact: Contact,
    test_user: User,
):
    """التحقق من أن المهمة ترصد التذاكر المتأخرة وتصعد أولويتها وتضيف تعليقاً داخلياً وتوسم is_sla_breached."""
    past_time = datetime.now(UTC) - timedelta(hours=2)

    ticket = Ticket(
        subject="تذكرة دعم متأخرة عن موعد الحل",
        description="تفاصيل المشكلة الفنية للعميل",
        status=TicketStatus.OPEN,
        priority=TicketPriority.LOW,
        contact_id=sample_contact.id,
        assigned_to_user_id=test_user.id,
        sla_deadline=past_time,
        is_sla_breached=False,
    )
    db_session.add(ticket)
    await db_session.commit()

    ticket_id = ticket.id

    # تشغيل المهمة الخلفية مع تمرير مصنع الجلسات
    ctx = {"session_factory": lambda: db_session}
    result = await check_sla_deadlines_task(ctx)

    assert result.get("breached_count", 0) >= 1
    assert ticket_id in result.get("escalated_ticket_ids", [])

    # التحقق من تحديث السجل في قاعدة البيانات
    refreshed_stmt = select(Ticket).where(Ticket.id == ticket_id)
    refreshed_res = await db_session.execute(refreshed_stmt)
    updated_ticket = refreshed_res.scalar_one()

    assert updated_ticket.is_sla_breached is True
    assert updated_ticket.priority == TicketPriority.MEDIUM  # تم التصعيد من LOW إلى MEDIUM

    # التحقق من تسجيل التعليق الداخلي التلقائي
    stmt = select(TicketComment).where(TicketComment.ticket_id == ticket_id)
    res = await db_session.execute(stmt)
    comments = res.scalars().all()
    assert len(comments) == 1
    assert "SLA Breach Escalation" in comments[0].content
    assert comments[0].is_internal is True


@pytest.mark.asyncio
async def test_sla_task_idempotency_on_consecutive_runs(
    db_session: AsyncSession,
    sample_contact: Contact,
    test_user: User,
):
    """التحقق من حتمية عدم التكرار: تشغيل المهمة للمرة الثانية لا يكرر التصعيد ولا يضاعف التعليقات."""
    past_time = datetime.now(UTC) - timedelta(hours=1)

    ticket = Ticket(
        subject="تذكرة لاختبار عدم التكرار",
        description="تفاصيل التذكرة",
        status=TicketStatus.IN_PROGRESS,
        priority=TicketPriority.MEDIUM,
        contact_id=sample_contact.id,
        assigned_to_user_id=test_user.id,
        sla_deadline=past_time,
        is_sla_breached=False,
    )
    db_session.add(ticket)
    await db_session.commit()
    ticket_id = ticket.id

    ctx = {"session_factory": lambda: db_session}

    # الدورة الأولى: تصعيد
    res1 = await check_sla_deadlines_task(ctx)
    assert ticket_id in res1.get("escalated_ticket_ids", [])

    # الدورة الثانية المباشرة: يجب أن تكون النتيجة 0 لتلك التذكرة
    res2 = await check_sla_deadlines_task(ctx)
    assert ticket_id not in res2.get("escalated_ticket_ids", [])

    # التأكد من عدم تكرار التعليق
    stmt = select(TicketComment).where(TicketComment.ticket_id == ticket_id)
    res = await db_session.execute(stmt)
    comments = res.scalars().all()
    assert len(comments) == 1


@pytest.mark.asyncio
async def test_sla_task_pauses_for_pending_customer_status(
    db_session: AsyncSession,
    sample_contact: Contact,
    test_user: User,
):
    """التحقق من احترام توقف ساعة الـ SLA عند انتظار رد العميل (PENDING_CUSTOMER)."""
    past_time = datetime.now(UTC) - timedelta(hours=5)

    ticket = Ticket(
        subject="تذكرة بانتظار رد العميل",
        description="تم الرد وننتظر رد العميل",
        status=TicketStatus.PENDING_CUSTOMER,
        priority=TicketPriority.HIGH,
        contact_id=sample_contact.id,
        assigned_to_user_id=test_user.id,
        sla_deadline=past_time,
        sla_paused_at=past_time,
        is_sla_breached=False,
    )
    db_session.add(ticket)
    await db_session.commit()
    ticket_id = ticket.id

    ctx = {"session_factory": lambda: db_session}
    result = await check_sla_deadlines_task(ctx)

    assert ticket_id not in result.get("escalated_ticket_ids", [])

    refreshed_stmt = select(Ticket).where(Ticket.id == ticket_id)
    refreshed_res = await db_session.execute(refreshed_stmt)
    updated_ticket = refreshed_res.scalar_one()

    assert updated_ticket.is_sla_breached is False
    assert updated_ticket.priority == TicketPriority.HIGH


@pytest.mark.asyncio
async def test_sla_task_excludes_resolved_and_closed_tickets(
    db_session: AsyncSession,
    sample_contact: Contact,
    test_user: User,
):
    """التحقق من استبعاد التذاكر المحلولة والمغلقة من فحص الـ SLA حتى لو كان الموعد في الماضي."""
    past_time = datetime.now(UTC) - timedelta(days=1)

    t_resolved = Ticket(
        subject="تذكرة تم حلها مسبقاً",
        status=TicketStatus.RESOLVED,
        priority=TicketPriority.MEDIUM,
        contact_id=sample_contact.id,
        assigned_to_user_id=test_user.id,
        sla_deadline=past_time,
        is_sla_breached=False,
    )
    t_closed = Ticket(
        subject="تذكرة أغلقت نهائياً",
        status=TicketStatus.CLOSED,
        priority=TicketPriority.LOW,
        contact_id=sample_contact.id,
        assigned_to_user_id=test_user.id,
        sla_deadline=past_time,
        is_sla_breached=False,
    )
    db_session.add_all([t_resolved, t_closed])
    await db_session.commit()

    ctx = {"session_factory": lambda: db_session}
    result = await check_sla_deadlines_task(ctx)

    assert t_resolved.id not in result.get("escalated_ticket_ids", [])
    assert t_closed.id not in result.get("escalated_ticket_ids", [])


@pytest.mark.asyncio
async def test_sla_task_excludes_soft_deleted_tickets(
    db_session: AsyncSession,
    sample_contact: Contact,
    test_user: User,
):
    """التحقق من استبعاد التذاكر المحذوفة ناعماً (is_deleted = True)."""
    past_time = datetime.now(UTC) - timedelta(hours=3)

    ticket = Ticket(
        subject="تذكرة محذوفة ناعماً",
        status=TicketStatus.OPEN,
        priority=TicketPriority.HIGH,
        contact_id=sample_contact.id,
        assigned_to_user_id=test_user.id,
        sla_deadline=past_time,
        is_sla_breached=False,
        is_deleted=True,
    )
    db_session.add(ticket)
    await db_session.commit()
    ticket_id = ticket.id

    ctx = {"session_factory": lambda: db_session}
    result = await check_sla_deadlines_task(ctx)

    assert ticket_id not in result.get("escalated_ticket_ids", [])

    refreshed_stmt = select(Ticket).where(Ticket.id == ticket_id)
    refreshed_res = await db_session.execute(refreshed_stmt)
    updated_ticket = refreshed_res.scalar_one()

    assert updated_ticket.is_sla_breached is False
