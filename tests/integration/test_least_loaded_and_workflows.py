from datetime import datetime

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from nexuscrm.modules.auth.models import User, UserRole
from nexuscrm.modules.contacts.models import Contact
from nexuscrm.modules.tickets.models import Ticket, TicketPriority, TicketStatus
from nexuscrm.modules.tickets.repository import ticket_repository
from nexuscrm.modules.tickets.schemas import TicketCreate
from nexuscrm.modules.tickets.service import ticket_service
from nexuscrm.modules.workflows.actions_executor import WorkflowExternalActions
from nexuscrm.modules.workflows.engine import interpolate_context, workflow_engine
from nexuscrm.modules.workflows.models import (
    WorkflowRunStatus,
    WorkflowStepStatus,
    WorkflowTriggerType,
)
from nexuscrm.modules.workflows.repository import workflow_repository


@pytest.mark.asyncio
async def test_least_loaded_agent_selection(db_session: AsyncSession):
    """التحقق من اختيار الوكيل الأقل عبئاً واستبعاد التذاكر المغلقة والوكلاء غير النشطين."""
    # 1. إنشاء وكيلين للدعم الفني
    agent_busy = User(
        email=f"agent_busy_{datetime.now().timestamp()}@test.com",
        hashed_password="hash",
        full_name="وكيل مشغول",
        role=UserRole.AGENT,
        is_active=True,
    )
    agent_free = User(
        email=f"agent_free_{datetime.now().timestamp()}@test.com",
        hashed_password="hash",
        full_name="وكيل متفرغ",
        role=UserRole.AGENT,
        is_active=True,
    )
    db_session.add_all([agent_busy, agent_free])
    await db_session.flush()

    # 2. إنشاء عميل وتذاكر نشطة للوكيل المشغول
    contact = Contact(name="عميل الاختبار", phone="+966500000001", email="c1@test.com")
    db_session.add(contact)
    await db_session.flush()

    ticket_active_1 = Ticket(
        subject="تذكرة 1",
        contact_id=contact.id,
        assigned_to_user_id=agent_busy.id,
        status=TicketStatus.OPEN,
        priority=TicketPriority.MEDIUM,
    )
    ticket_active_2 = Ticket(
        subject="تذكرة 2",
        contact_id=contact.id,
        assigned_to_user_id=agent_busy.id,
        status=TicketStatus.IN_PROGRESS,
        priority=TicketPriority.HIGH,
    )
    # تذكرة مغلقة للوكيل المتفرغ لا ينبغي أن تُحتسب ضمن عبء العمل النشط
    ticket_closed = Ticket(
        subject="تذكرة قديمة محلولة",
        contact_id=contact.id,
        assigned_to_user_id=agent_free.id,
        status=TicketStatus.CLOSED,
        priority=TicketPriority.LOW,
    )
    db_session.add_all([ticket_active_1, ticket_active_2, ticket_closed])
    await db_session.flush()

    # 3. الاستعلام عن أقل موظف
    least_agent_id = await ticket_repository.get_least_loaded_agent(db_session)
    assert least_agent_id is not None
    # لا يمكن أبداً أن يتم اختيار الوكيل المشغول لأن لديه تذكرتين نشطتين
    assert least_agent_id != agent_busy.id

    # والتأكد من أن الوكيل المختار لديه 0 تذاكر نشطة
    from sqlalchemy import and_, func, select

    active_count = (
        await db_session.execute(
            select(func.count(Ticket.id)).where(
                and_(
                    Ticket.assigned_to_user_id == least_agent_id,
                    Ticket.status.in_([TicketStatus.OPEN, TicketStatus.IN_PROGRESS]),
                    Ticket.is_deleted.is_(False),
                )
            )
        )
    ).scalar_one()
    assert active_count == 0


@pytest.mark.asyncio
async def test_create_ticket_auto_assignment(db_session: AsyncSession):
    """التحقق من إسناد التذكرة تلقائياً لأقل موظف عند ترك حقل assigned_to_user_id فارغاً."""
    agent = User(
        email=f"auto_agent_{datetime.now().timestamp()}@test.com",
        hashed_password="hash",
        full_name="وكيل التوزيع الآلي",
        role=UserRole.AGENT,
        is_active=True,
    )
    contact = Contact(name="عميل تذكرة", phone="+966500000002", email="c2@test.com")
    db_session.add_all([agent, contact])
    await db_session.flush()

    ticket_in = TicketCreate(
        contact_id=contact.id,
        subject="مشكلة فنية تلقائية",
        description="تفاصيل المشكلة الفنية",
        priority=TicketPriority.HIGH,
        assigned_to_user_id=None,  # توزيع تلقائي
    )
    created = await ticket_service.create_ticket(db_session, ticket_in)
    assert created.assigned_to_user_id is not None
    assert created.sla_deadline is not None


@pytest.mark.asyncio
async def test_missing_email_resilience(db_session: AsyncSession):
    """التحقق من عدم انهيار خطوة البريد وتسجيل حالة skipped عند فقدان البريد."""
    node_data = {
        "to_email": "{{contact.email}}",
        "subject": "عرض خاص",
        "body": "مرحباً {{contact.name}}، هذا عرض تجريبي",
    }
    context_without_email = {
        "name": "عميل بدون بريد",
        "email": None,
        "contact": {"name": "عميل بدون بريد", "email": ""},
    }

    result = await WorkflowExternalActions.execute_send_email(
        node_data=node_data,
        context=context_without_email,
        interpolate_fn=interpolate_context,
    )

    assert result["sent"] is False
    assert result["status"] == "skipped"
    assert result["reason"] == "missing_or_invalid_email"


@pytest.mark.asyncio
async def test_workflow_create_deal_action(db_session: AsyncSession):
    """التحقق من قيام محرك المسارات بفتح صفقة جديدة في الكانبان وربطها بالعميل."""
    from nexuscrm.modules.workflows.schemas import WorkflowCreate

    contact = Contact(name="عميل الصفقة", phone="+966500000003", email="c3@test.com")
    db_session.add(contact)
    await db_session.flush()

    wf_in = WorkflowCreate(
        name="مسار فتح صفقة",
        trigger_type=WorkflowTriggerType.CONTACT_CREATED,
        description="مسار اختباري",
    )
    workflow = await workflow_repository.create_workflow(
        db_session,
        data=wf_in,
        user_id=None,
    )
    run = await workflow_repository.create_run(
        db_session,
        workflow_id=workflow.id,
        contact_id=contact.id,
        context_data={"name": contact.name, "contact": {"name": contact.name}},
    )

    action_config = {
        "action": "create_deal",
        "title": "فرصة جديدة: {{contact.name}}",
        "value": "7500.00",
        "stage": "qualified",
        "probability": 70,
    }

    output = await workflow_engine._execute_action(db_session, action_config, run)
    assert output["action"] == "create_deal"
    assert output["status"] == "created"
    assert output["deal_id"] is not None
    assert output["value"] == 7500.0


@pytest.mark.asyncio
async def test_full_onboarding_pipeline_workflow(db_session: AsyncSession):
    """
    اختبار متكامل وشامل للمسار التلقائي المطلوب كاملاً:
    المشغل (Contact Created) -> تأخير 5 دقائق -> إرسال بريد العرض -> تأخير 5 دقائق -> فتح صفقة في الكانبان.
    """
    from nexuscrm.modules.workflows.schemas import WorkflowCreate

    # 1. إنشاء عميل للاختبار
    contact = Contact(
        name="عبدالله التميمي",
        email="abdullah@example.com",
        phone="+966555123456",
        company="مؤسسة التميمي للتجارة",
    )
    db_session.add(contact)
    await db_session.flush()

    # 2. بناء مخطط المسار الشبكي الكامل (5 عقد متسلسلة)
    workflow_graph = {
        "nodes": [
            {
                "id": "node_trigger",
                "type": "trigger",
                "name": "تسجيل عميل جديد",
                "config": {"trigger": "contact.created"},
                "next": "node_delay_1",
            },
            {
                "id": "node_delay_1",
                "type": "delay",
                "name": "مؤقت 5 دقائق أول",
                "config": {"minutes": 5},
                "next": "node_email",
            },
            {
                "id": "node_email",
                "type": "action",
                "name": "إرسال بريد العرض التجريبي",
                "config": {
                    "action": "send_email",
                    "subject": "عرض خاص: خصم 30% على منتجاتنا الحصرية",
                    "body": "مرحباً {{contact.name}}، يسعدنا تقديم عرض حصري لك على باقة منتجاتنا الجديدة...",
                    "to": "{{contact.email}}",
                },
                "next": "node_delay_2",
            },
            {
                "id": "node_delay_2",
                "type": "delay",
                "name": "مؤقت 5 دقائق ثانٍ",
                "config": {"minutes": 5},
                "next": "node_deal",
            },
            {
                "id": "node_deal",
                "type": "action",
                "name": "فتح صفقة في الكانبان",
                "config": {
                    "action": "create_deal",
                    "title": "فرصة بيعية: {{contact.name}}",
                    "value": "5000.00",
                    "stage": "lead",
                    "notes": "تم إنشاء الصفقة تلقائياً بعد استلام العرض الترويجي الأول",
                },
                "next": None,
            },
        ],
        "connections": [
            {"from": "node_trigger", "to": "node_delay_1"},
            {"from": "node_delay_1", "to": "node_email"},
            {"from": "node_email", "to": "node_delay_2"},
            {"from": "node_delay_2", "to": "node_deal"},
        ],
    }

    wf_in = WorkflowCreate(
        name="مسار الترحيب بالعميل الجديد والترويج البيعي",
        trigger_type=WorkflowTriggerType.CONTACT_CREATED,
        description="مسار متكامل يرحب بالعميل ويرسل له العرض ثم يفتح صفقة بيعية في الكانبان",
        workflow_graph=workflow_graph,
        is_active=True,
    )
    workflow = await workflow_repository.create_workflow(db_session, data=wf_in)

    # 3. إطلاق المسار في وضع المحاكاة والاختبار
    run = await workflow_repository.create_run(
        db_session,
        workflow_id=workflow.id,
        contact_id=contact.id,
        context_data={
            "contact_id": contact.id,
            "name": contact.name,
            "email": contact.email,
            "phone": contact.phone,
            "company": contact.company,
            "contact": {
                "name": contact.name,
                "email": contact.email,
                "phone": contact.phone,
                "company": contact.company,
            },
            "test_mode": True,  # محاكاة المؤقتات الزمنية واكتمال المسار للعرض اللحظي
        },
    )

    # 4. تنفيذ المسار بالكامل عبر المحرك
    executed_run = await workflow_engine.execute_run(db_session, run.id)
    assert executed_run is not None
    assert executed_run.status == WorkflowRunStatus.COMPLETED

    # 5. التحقق من سجل الخطوات (5 خطوات مسجلة بالترتيب وكلها ناجحة)
    step_logs = await workflow_repository.list_step_logs(db_session, executed_run.id)
    assert len(step_logs) == 5

    step_types = [step.node_type for step in step_logs]
    assert step_types == ["trigger", "delay", "action", "delay", "action"]

    # فحص خطوة البريد
    email_step = next(s for s in step_logs if s.node_id == "node_email")
    assert email_step.status == WorkflowStepStatus.SUCCESS
    assert email_step.output_data["action"] == "send_email"

    # فحص خطوة الصفقة
    deal_step = next(s for s in step_logs if s.node_id == "node_deal")
    assert deal_step.status == WorkflowStepStatus.SUCCESS
    assert deal_step.output_data["action"] == "create_deal"
    assert deal_step.output_data["deal_id"] is not None
    assert deal_step.output_data["value"] == 5000.0
