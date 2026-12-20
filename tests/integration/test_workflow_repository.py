"""اختبارات تكامل مستودع بيانات مسارات العمل (WorkflowRepository Integration Tests)."""

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from nexuscrm.modules.workflows.models import (
    WorkflowRunStatus,
    WorkflowStepStatus,
    WorkflowTriggerType,
)
from nexuscrm.modules.workflows.repository import workflow_repository
from nexuscrm.modules.workflows.schemas import (
    WorkflowCreate,
    WorkflowNode,
)


@pytest.mark.asyncio
async def test_create_and_get_workflow(db_session: AsyncSession):
    """التحقق من إنشاء مسار عمل في قاعدة البيانات واسترجاعه."""
    graph_data = {
        "nodes": [
            {
                "id": "node_trigger",
                "type": "trigger",
                "name": "مُشغّل العميل الجديد",
                "config": {},
                "next": "node_send_email",
            },
            {
                "id": "node_send_email",
                "type": "action",
                "name": "إرسال إيميل ترحيبي",
                "config": {"template_id": "welcome_email"},
                "next": None,
            },
        ]
    }

    create_data = WorkflowCreate(
        name="مسار الترحيب بالعملاء الجدد",
        description="إرسال إيميل ترحيبي تلقائياً عند تسجيل العميل",
        trigger_type=WorkflowTriggerType.CONTACT_CREATED,
        trigger_config={"source": "website"},
        workflow_graph=graph_data,
        is_active=True,
    )

    wf = await workflow_repository.create_workflow(db_session, create_data)
    assert wf.id is not None
    assert wf.name == "مسار الترحيب بالعملاء الجدد"
    assert wf.trigger_type == WorkflowTriggerType.CONTACT_CREATED
    assert wf.is_active is True

    # جلب المسار بالـ ID
    fetched = await workflow_repository.get_by_id(db_session, wf.id)
    assert fetched is not None
    assert fetched.id == wf.id
    assert fetched.workflow_graph["nodes"][1]["id"] == "node_send_email"


@pytest.mark.asyncio
async def test_list_active_by_trigger(db_session: AsyncSession):
    """التحقق من فلترة المسارات النشطة المرتبطة بمشغل محدد."""
    # مسار نشط
    await workflow_repository.create_workflow(
        db_session,
        WorkflowCreate(
            name="مسار الصفقات الرابحة 1",
            trigger_type=WorkflowTriggerType.DEAL_STAGE_CHANGED,
            is_active=True,
        ),
    )

    # مسار معطل (is_active=False)
    await workflow_repository.create_workflow(
        db_session,
        WorkflowCreate(
            name="مسار الصفقات الرابحة المعطل",
            trigger_type=WorkflowTriggerType.DEAL_STAGE_CHANGED,
            is_active=False,
        ),
    )

    # مسار لمشغل مختلف
    await workflow_repository.create_workflow(
        db_session,
        WorkflowCreate(
            name="مسار تذاكر الدعم",
            trigger_type=WorkflowTriggerType.TICKET_CREATED,
            is_active=True,
        ),
    )

    active_deal_wfs = await workflow_repository.list_active_by_trigger(
        db_session, WorkflowTriggerType.DEAL_STAGE_CHANGED
    )
    names = [w.name for w in active_deal_wfs]
    assert "مسار الصفقات الرابحة 1" in names
    assert "مسار الصفقات الرابحة المعطل" not in names
    assert "مسار تذاكر الدعم" not in names


@pytest.mark.asyncio
async def test_soft_delete_and_restore_workflow(db_session: AsyncSession):
    """التحقق من الحذف الناعم للمسار واسترجاعه."""
    wf = await workflow_repository.create_workflow(
        db_session,
        WorkflowCreate(
            name="مسار مؤقت للحذف",
            trigger_type=WorkflowTriggerType.MANUAL,
        ),
    )

    # حذف ناعم
    await workflow_repository.soft_delete_workflow(db_session, wf)

    # لا يظهر في البحث العادي
    not_found = await workflow_repository.get_by_id(db_session, wf.id, include_deleted=False)
    assert not_found is None

    # يظهر عند طلب المحذوفات
    found_deleted = await workflow_repository.get_by_id(db_session, wf.id, include_deleted=True)
    assert found_deleted is not None
    assert found_deleted.is_deleted is True

    # استرجاع
    restored = await workflow_repository.restore_workflow(db_session, found_deleted)
    assert restored.is_deleted is False

    active_again = await workflow_repository.get_by_id(db_session, wf.id, include_deleted=False)
    assert active_again is not None


@pytest.mark.asyncio
async def test_workflow_runs_and_step_logging_lifecycle(db_session: AsyncSession):
    """التحقق من دورة حياة جلسة التشغيل وتحديث الحالة وتسجيل الخطوات."""
    wf = await workflow_repository.create_workflow(
        db_session,
        WorkflowCreate(
            name="مسار السلات المتروكة",
            trigger_type=WorkflowTriggerType.WEBHOOK_RECEIVED,
        ),
    )

    # 1. إنشاء جلسة تشغيل بحالة RUNNING
    run = await workflow_repository.create_run(
        db_session,
        workflow_id=wf.id,
        context_data={"cart_id": "cart_999", "total_price": 450},
        current_node_id="node_delay_1hour",
        status=WorkflowRunStatus.RUNNING,
    )
    assert run.id is not None
    assert run.status == WorkflowRunStatus.RUNNING

    # 2. تسجيل خطوة أولى
    log1 = await workflow_repository.log_step(
        db_session,
        run_id=run.id,
        node_id="node_delay_1hour",
        node_type="delay",
        action_name="wait_60_minutes",
        input_data={"minutes": 60},
        output_data={"scheduled_resume": "2026-10-15T21:00:00Z"},
        status=WorkflowStepStatus.SUCCESS,
    )
    assert log1.id is not None

    # 3. تحديث حالة الجلسة إلى WAITING أثناء الانتظار
    await workflow_repository.update_run(
        db_session,
        run=run,
        status=WorkflowRunStatus.WAITING,
        current_node_id="node_send_whatsapp",
    )
    assert run.status == WorkflowRunStatus.WAITING

    # 4. تسجيل خطوة ثانية (إرسال رسالة)
    await workflow_repository.log_step(
        db_session,
        run_id=run.id,
        node_id="node_send_whatsapp",
        node_type="action",
        action_name="send_whatsapp_template",
        input_data={"phone": "+966500000000", "template": "cart_reminder"},
        output_data={"message_id": "meta_msg_abc123", "status": "delivered"},
        status=WorkflowStepStatus.SUCCESS,
    )

    # 5. إنهاء المسار واكتماله
    updated_run = await workflow_repository.update_run(
        db_session,
        run=run,
        status=WorkflowRunStatus.COMPLETED,
        completed=True,
    )
    assert updated_run.status == WorkflowRunStatus.COMPLETED
    assert updated_run.completed_at is not None

    # 6. جلب سجل الحركات للتحقق من الترتيب الزمني
    logs = await workflow_repository.list_step_logs(db_session, run.id)
    assert len(logs) == 2
    assert logs[0].node_id == "node_delay_1hour"
    assert logs[1].node_id == "node_send_whatsapp"


def test_workflow_node_schema_validation():
    """التحقق من صحة مخطط العقدة بـ Pydantic v2."""
    node = WorkflowNode(
        id="cond_1",
        type="condition",
        name="فحص قيمة السلة",
        config={"field": "total", "operator": ">=", "value": 100},
        on_true="action_vip_discount",
        on_false="action_standard_followup",
    )
    assert node.id == "cond_1"
    assert node.on_true == "action_vip_discount"
    assert node.on_false == "action_standard_followup"
    assert node.next is None
