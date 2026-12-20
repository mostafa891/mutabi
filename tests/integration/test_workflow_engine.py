"""اختبارات تكامل محرك تنفيذ مسارات العمل (Workflow Execution Engine Tests)."""

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from nexuscrm.modules.contacts.models import Contact, ContactStage
from nexuscrm.modules.tickets.models import Ticket
from nexuscrm.modules.workflows.engine import (
    evaluate_condition,
    interpolate_context,
    workflow_engine,
)
from nexuscrm.modules.workflows.models import (
    WorkflowRunStatus,
    WorkflowStepStatus,
    WorkflowTriggerType,
)
from nexuscrm.modules.workflows.repository import workflow_repository
from nexuscrm.modules.workflows.schemas import WorkflowCreate
from nexuscrm.modules.workflows.service import workflow_service


def test_condition_evaluation():
    """التحقق من دقة تقييم الشروط المختلفة."""
    context = {
        "cart": {"total": 450, "items_count": 3},
        "contact": {"stage": "lead", "tags": ["vip", "retail"]},
        "score": 85,
    }

    # أكبر من وأصغر من
    assert (
        evaluate_condition({"field": "cart.total", "operator": ">=", "value": 400}, context) is True
    )
    assert (
        evaluate_condition({"field": "cart.total", "operator": "<", "value": 100}, context) is False
    )

    # مساواة
    assert (
        evaluate_condition(
            {"field": "contact.stage", "operator": "equals", "value": "lead"}, context
        )
        is True
    )
    assert (
        evaluate_condition({"field": "contact.stage", "operator": "!=", "value": "won"}, context)
        is True
    )

    # تضمين في القوائم
    assert (
        evaluate_condition(
            {"field": "contact.tags", "operator": "contains", "value": "vip"}, context
        )
        is True
    )
    assert (
        evaluate_condition(
            {"field": "contact.tags", "operator": "contains", "value": "wholesale"}, context
        )
        is False
    )


def test_context_interpolation():
    """التحقق من استبدال المتغيرات النصية في القوالب."""
    context = {
        "contact": {"name": "خالد المنصور", "city": "الرياض"},
        "coupon": "PROMO20",
    }
    template = "أهلاً بك يا {{contact.name}} في {{contact.city}}، استخدم كود: {{coupon}}"
    result = interpolate_context(template, context)
    assert result == "أهلاً بك يا خالد المنصور في الرياض، استخدم كود: PROMO20"


@pytest.mark.asyncio
async def test_engine_executes_sequential_actions(db_session: AsyncSession):
    """التحقق من تنفيذ مسار عمل تسلسلي يقوم بتحديث مرحلة العميل."""
    # 1. إنشاء عميل تجريبي
    contact = Contact(
        name="عميل المسار",
        email="workflow_test@example.com",
        stage=ContactStage.LEAD,
        is_deleted=False,
    )
    db_session.add(contact)
    await db_session.commit()
    await db_session.refresh(contact)

    # 2. إنشاء مسار عمل: Trigger -> Action (Update Stage to Qualified)
    graph = {
        "nodes": [
            {
                "id": "node_trigger",
                "type": "trigger",
                "config": {},
                "next": "node_update_stage",
            },
            {
                "id": "node_update_stage",
                "type": "action",
                "config": {
                    "action": "update_contact_stage",
                    "stage": "qualified",
                },
                "next": None,
            },
        ]
    }

    wf = await workflow_repository.create_workflow(
        db_session,
        WorkflowCreate(
            name="ترقية العميل التلقائية",
            trigger_type=WorkflowTriggerType.CONTACT_CREATED,
            workflow_graph=graph,
            is_active=True,
        ),
    )

    # 3. إنشاء جلسة تشغيل وتشغيلها عبر المحرك
    run = await workflow_repository.create_run(
        db_session,
        workflow_id=wf.id,
        contact_id=contact.id,
        context_data={"source": "direct"},
    )

    executed_run = await workflow_engine.execute_run(db_session, run.id)
    assert executed_run is not None
    assert executed_run.status == WorkflowRunStatus.COMPLETED

    # 4. التحقق من تحديث مرحلة العميل في قاعدة البيانات
    await db_session.refresh(contact)
    assert contact.stage == ContactStage.QUALIFIED

    # 5. التحقق من تسجيل الخطوات
    logs = await workflow_repository.list_step_logs(db_session, run.id)
    assert len(logs) == 2
    assert logs[0].node_type == "trigger"
    assert logs[1].node_type == "action"
    assert logs[1].action_name == "update_contact_stage"
    assert logs[1].status == WorkflowStepStatus.SUCCESS


@pytest.mark.asyncio
async def test_engine_condition_branching(db_session: AsyncSession):
    """التحقق من تفرع المسار عبر شرط IF / ELSE."""
    contact = Contact(
        name="عميل الشرط",
        email="condition_test@example.com",
        stage=ContactStage.LEAD,
        is_deleted=False,
    )
    db_session.add(contact)
    await db_session.commit()
    await db_session.refresh(contact)

    # المخطط: إذا قيمة الطلب >= 1000 ينشئ تذكرة VIP، وإلا ينشئ تفاعل عادي
    graph = {
        "nodes": [
            {
                "id": "node_check_value",
                "type": "condition",
                "config": {
                    "field": "order.total",
                    "operator": ">=",
                    "value": 1000,
                },
                "on_true": "node_create_vip_ticket",
                "on_false": "node_update_stage",
            },
            {
                "id": "node_create_vip_ticket",
                "type": "action",
                "config": {
                    "action": "create_ticket",
                    "subject": "متابعة عميل VIP ذو طلب كبير",
                    "priority": "urgent",
                },
                "next": None,
            },
            {
                "id": "node_update_stage",
                "type": "action",
                "config": {
                    "action": "update_contact_stage",
                    "stage": "qualified",
                },
                "next": None,
            },
        ]
    }

    wf = await workflow_repository.create_workflow(
        db_session,
        WorkflowCreate(
            name="مسار فحص قيمة الطلب",
            trigger_type=WorkflowTriggerType.WEBHOOK_RECEIVED,
            workflow_graph=graph,
            is_active=True,
        ),
    )

    # حالة الطلب الكبير (Total = 1500 -> يجب أن ينفذ مسار الـ VIP Ticket)
    run_vip = await workflow_repository.create_run(
        db_session,
        workflow_id=wf.id,
        contact_id=contact.id,
        context_data={"order": {"total": 1500}},
        current_node_id="node_check_value",
    )
    res_vip = await workflow_engine.execute_run(db_session, run_vip.id)
    assert res_vip.status == WorkflowRunStatus.COMPLETED

    vip_logs = await workflow_repository.list_step_logs(db_session, run_vip.id)
    executed_nodes = [log.node_id for log in vip_logs]
    assert "node_check_value" in executed_nodes
    assert "node_create_vip_ticket" in executed_nodes
    assert "node_update_stage" not in executed_nodes


@pytest.mark.asyncio
async def test_engine_handles_delay_node(db_session: AsyncSession):
    """التحقق من توقف المسار عند عقدة التأخير (Delay) وتعليق الجلسة كـ WAITING."""
    graph = {
        "nodes": [
            {
                "id": "node_delay",
                "type": "delay",
                "config": {"minutes": 30},
                "next": "node_ticket",
            },
            {
                "id": "node_ticket",
                "type": "action",
                "config": {"action": "create_ticket", "subject": "تذكرة بعد التأخير"},
                "next": None,
            },
        ]
    }

    wf = await workflow_repository.create_workflow(
        db_session,
        WorkflowCreate(
            name="مسار مؤجل",
            trigger_type=WorkflowTriggerType.MANUAL,
            workflow_graph=graph,
            is_active=True,
        ),
    )

    run = await workflow_repository.create_run(
        db_session,
        workflow_id=wf.id,
        current_node_id="node_delay",
    )

    # تنفيذ المسار
    res_run = await workflow_engine.execute_run(db_session, run.id)
    # يجب أن تتوقف الجلسة عند WAITING وتجهز node_ticket للاستئناف
    assert res_run.status == WorkflowRunStatus.WAITING
    assert res_run.current_node_id == "node_ticket"


@pytest.mark.asyncio
async def test_service_dispatches_event_end_to_end(db_session: AsyncSession):
    """التحقق من عمل موزع الأحداث (Event Dispatcher) واكتمال الجلسات تلقائياً."""
    contact = Contact(
        name="عميل الحدث", email="dispatcher@example.com", stage=ContactStage.LEAD, is_deleted=False
    )
    db_session.add(contact)
    await db_session.commit()
    await db_session.refresh(contact)

    # مسار مربوط بحدث إنشاء عميل
    graph = {
        "nodes": [
            {
                "id": "node_action",
                "type": "action",
                "config": {
                    "action": "create_ticket",
                    "subject": "تذكرة ترحيبية بالعميل: {{contact_name}}",
                    "priority": "low",
                },
                "next": None,
            }
        ]
    }

    await workflow_repository.create_workflow(
        db_session,
        WorkflowCreate(
            name="مسار الترحيب العام",
            trigger_type=WorkflowTriggerType.CONTACT_CREATED,
            workflow_graph=graph,
            is_active=True,
        ),
    )

    # إطلاق الحدث عبر الخدمة
    runs = await workflow_service.dispatch_event(
        db_session,
        trigger_type=WorkflowTriggerType.CONTACT_CREATED,
        payload={"contact_name": contact.name, "city": "جدة"},
        contact_id=contact.id,
        redis_pool=None,  # تنفيذ متزامن في بيئة الاختبار
    )

    assert len(runs) >= 1
    assert any(r.status == WorkflowRunStatus.COMPLETED for r in runs)

    # التحقق من إنشاء التذكرة بنجاح في قاعدة البيانات
    tickets = (
        await db_session.execute(Ticket.__table__.select().where(Ticket.contact_id == contact.id))
    ).fetchall()
    assert len(tickets) >= 1
