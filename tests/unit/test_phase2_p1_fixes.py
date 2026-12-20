"""
اختبارات التحقق الصارمة لإصلاحات المرحلة 2 (P1 Core Alignment Verification).
يغطي هذا الملف:
1. اختبارات توحيد النسيج الحدثي لـ TICKET_CREATED و TICKET_SLA_BREACHED و CONTACT_CREATED.
2. اختبارات الحذف الناعم المتسلسل (Cascading Soft Delete) للصفقات والتذاكر.
3. اختبارات التحقق الحي من حالة العميل (JIT State Verification) عند استئناف الـ Workflows.
"""

from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from nexuscrm.core.event_bus import event_bus
from nexuscrm.core.events import CustomerEvent, EventTypes
from nexuscrm.modules.contacts.models import Contact, ContactStage
from nexuscrm.modules.contacts.schemas import ContactCreate
from nexuscrm.modules.contacts.service import ContactService
from nexuscrm.modules.pipeline.models import Deal
from nexuscrm.modules.tickets.models import Ticket, TicketPriority, TicketStatus
from nexuscrm.modules.tickets.schemas import TicketCreate
from nexuscrm.modules.tickets.service import TicketService
from nexuscrm.modules.workflows.engine import WorkflowExecutionEngine
from nexuscrm.modules.workflows.models import WorkflowRun, WorkflowRunStatus


@pytest.mark.asyncio
async def test_ticket_service_publishes_ticket_created_event():
    """التحقق من أن إنشاء تذكرة ينشر حدث TICKET_CREATED عبر event_bus."""
    mock_db = AsyncMock(spec=AsyncSession)
    mock_exec_res = MagicMock()
    mock_exec_res.scalars.return_value.all.return_value = []
    mock_db.execute.return_value = mock_exec_res
    mock_repo = AsyncMock()

    mock_ticket = Ticket(
        id=42,
        contact_id=10,
        subject="مشكلة تقنية في البوابة",
        priority=TicketPriority.HIGH,
        status=TicketStatus.OPEN,
        assigned_to_user_id=5,
    )
    mock_repo.create_ticket.return_value = mock_ticket

    service = TicketService(ticket_repo=mock_repo)

    received_events = []

    async def listener(evt: CustomerEvent, db: AsyncSession | None = None):
        received_events.append(evt)

    event_bus.subscribe(EventTypes.TICKET_CREATED, listener)

    with (
        patch("nexuscrm.workers.queue.enqueue_ticket_embedding", new_callable=AsyncMock),
        patch(
            "nexuscrm.modules.contacts.repository.contact_repository.get_by_id",
            new_callable=AsyncMock,
        ) as mock_get_contact,
    ):
        mock_get_contact.return_value = Contact(id=10, name="عميل تجريبي")
        await service.create_ticket(
            mock_db,
            TicketCreate(
                contact_id=10,
                subject="مشكلة تقنية في البوابة",
                priority=TicketPriority.HIGH,
                assigned_to_user_id=5,
            ),
        )

    event_bus.unsubscribe(EventTypes.TICKET_CREATED, listener)

    assert len(received_events) == 1
    assert received_events[0].name == EventTypes.TICKET_CREATED
    assert received_events[0].contact_id == 10
    assert received_events[0].payload["ticket_id"] == 42


@pytest.mark.asyncio
async def test_sla_escalation_publishes_ticket_sla_breached_event():
    """التحقق من أن تصعيد مهل الـ SLA المتأخرة ينشر حدث TICKET_SLA_BREACHED عبر event_bus."""
    mock_db = AsyncMock(spec=AsyncSession)
    mock_repo = AsyncMock()

    overdue_ticket = Ticket(
        id=88,
        contact_id=15,
        subject="تأخر رد العميل",
        priority=TicketPriority.MEDIUM,
        status=TicketStatus.OPEN,
        sla_deadline=datetime.now(UTC) - timedelta(hours=2),
        is_sla_breached=False,
        assigned_to_user_id=3,
    )

    mock_db_res = MagicMock()
    mock_db_res.scalars.return_value.all.return_value = [overdue_ticket]
    mock_db.execute.return_value = mock_db_res
    mock_db.commit = AsyncMock()

    service = TicketService(ticket_repo=mock_repo)

    received_breach_events = []

    async def breach_listener(evt: CustomerEvent, db: AsyncSession | None = None):
        received_breach_events.append(evt)

    event_bus.subscribe(EventTypes.TICKET_SLA_BREACHED, breach_listener)

    await service.check_and_escalate_sla_breaches(mock_db)

    event_bus.unsubscribe(EventTypes.TICKET_SLA_BREACHED, breach_listener)

    assert len(received_breach_events) == 1
    assert received_breach_events[0].name == EventTypes.TICKET_SLA_BREACHED
    assert received_breach_events[0].payload["ticket_id"] == 88
    assert overdue_ticket.is_sla_breached is True


@pytest.mark.asyncio
async def test_contact_service_publishes_contact_created_event():
    """التحقق من أن إنشاء عميل ينشر حدث CONTACT_CREATED عبر event_bus."""
    mock_db = AsyncMock(spec=AsyncSession)
    mock_exec_res = MagicMock()
    mock_exec_res.scalars.return_value.all.return_value = []
    mock_db.execute.return_value = mock_exec_res
    mock_repo = AsyncMock()

    mock_contact = Contact(
        id=77,
        name="سارة المنصور",
        email="sara@example.com",
        phone="+966511223344",
        stage=ContactStage.LEAD,
        owner_id=2,
    )
    mock_repo.get_by_email.return_value = None
    mock_repo.get_by_phone.return_value = None
    mock_repo.exists_by_email.return_value = False
    mock_repo.exists_by_phone.return_value = False
    mock_repo.create.return_value = mock_contact

    service = ContactService(contact_repo=mock_repo)

    received_contact_events = []

    async def contact_listener(evt: CustomerEvent, db: AsyncSession | None = None):
        received_contact_events.append(evt)

    event_bus.subscribe(EventTypes.CONTACT_CREATED, contact_listener)

    with patch("nexuscrm.workers.queue.enqueue_contact_embedding", new_callable=AsyncMock):
        await service.create_contact(
            mock_db,
            ContactCreate(
                name="سارة المنصور",
                email="sara@example.com",
                phone="+966511223344",
                stage=ContactStage.LEAD,
                owner_id=2,
            ),
        )

    event_bus.unsubscribe(EventTypes.CONTACT_CREATED, contact_listener)

    assert len(received_contact_events) == 1
    assert received_contact_events[0].name == EventTypes.CONTACT_CREATED
    assert received_contact_events[0].contact_id == 77


@pytest.mark.asyncio
async def test_contact_soft_delete_cascades_to_deals_and_tickets():
    """التحقق من أن حذف العميل ناعماً يؤدي تلقائياً إلى وسم صفقاته وتذاكره بـ is_deleted = True."""
    mock_db = AsyncMock(spec=AsyncSession)
    mock_repo = AsyncMock()

    mock_contact = Contact(id=50, name="أحمد علي")
    mock_repo.get_by_id.return_value = mock_contact
    mock_repo.soft_delete.return_value = mock_contact

    active_deal = Deal(id=101, contact_id=50, is_deleted=False)
    active_ticket = Ticket(id=201, contact_id=50, is_deleted=False)

    deals_res = MagicMock()
    deals_res.scalars.return_value.all.return_value = [active_deal]

    tickets_res = MagicMock()
    tickets_res.scalars.return_value.all.return_value = [active_ticket]

    mock_db.execute.side_effect = [deals_res, tickets_res]
    mock_db.commit = AsyncMock()

    service = ContactService(contact_repo=mock_repo)
    service.guard_contact_deletion = AsyncMock()
    await service.soft_delete_contact(mock_db, contact_id=50)

    # التأكد من وسم الصفقات والتذاكر كمحذوفة ناعماً
    assert active_deal.is_deleted is True
    assert active_deal.deleted_at is not None
    assert active_ticket.is_deleted is True
    assert active_ticket.deleted_at is not None
    mock_db.commit.assert_called()


@pytest.mark.asyncio
async def test_resume_workflow_jit_cancels_if_contact_deleted():
    """التحقق من أن استئناف مسار عمل معلق يلغي الجلسة إذا كان العميل محذوفاً ناعماً (JIT Check)."""
    mock_db = AsyncMock(spec=AsyncSession)

    run = WorkflowRun(
        id=555,
        workflow_id=10,
        contact_id=99,
        status=WorkflowRunStatus.WAITING,
        current_node_id="node_delay_step",
    )

    deleted_contact = Contact(id=99, name="عميل محذوف", is_deleted=True)
    mock_db.get.return_value = deleted_contact
    mock_res = MagicMock()
    mock_res.scalar_one_or_none.return_value = run
    mock_db.execute = AsyncMock(return_value=mock_res)

    with (
        patch(
            "nexuscrm.modules.workflows.repository.workflow_repository.get_run_by_id",
            new_callable=AsyncMock,
        ) as mock_get_run,
        patch(
            "nexuscrm.modules.workflows.repository.workflow_repository.update_run",
            new_callable=AsyncMock,
        ) as mock_update_run,
    ):
        mock_get_run.return_value = run

        engine = WorkflowExecutionEngine()
        await engine.resume_delayed_workflow(mock_db, run_id=555, start_node_id="node_delay_step")

        mock_update_run.assert_called_once()
        call_kwargs = mock_update_run.call_args[1]
        assert call_kwargs["status"] == WorkflowRunStatus.CANCELLED
        assert "محذوف ناعماً" in call_kwargs["error_message"]
