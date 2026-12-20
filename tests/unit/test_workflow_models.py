"""اختبارات الوحدة لنماذج موديول مسارات العمل (Workflow Domain Models)."""

from nexuscrm.modules.workflows.models import (
    Workflow,
    WorkflowRun,
    WorkflowRunStatus,
    WorkflowStepLog,
    WorkflowStepStatus,
    WorkflowTriggerType,
)


def test_workflow_model_instantiation():
    """التحقق من إنشاء كائن مسار العمل وقيم الحقول الافتراضية."""
    wf = Workflow(
        name="مسار السلات المتروكة",
        description="إرسال رسالة وكوبون عند ترك السلة لأكثر من ساعتين",
        trigger_type=WorkflowTriggerType.WEBHOOK_RECEIVED,
        trigger_config={"event": "abandoned_cart", "min_value": 100},
        workflow_graph={
            "nodes": [
                {"id": "node_1", "type": "delay", "config": {"minutes": 120}},
                {"id": "node_2", "type": "action_whatsapp", "config": {"template": "coupon"}},
            ]
        },
        is_active=True,
        is_deleted=False,
    )

    assert wf.name == "مسار السلات المتروكة"
    assert wf.trigger_type == WorkflowTriggerType.WEBHOOK_RECEIVED
    assert wf.is_active is True
    assert wf.is_deleted is False
    assert len(wf.workflow_graph["nodes"]) == 2
    assert "Workflow" in repr(wf)


def test_workflow_soft_delete():
    """التحقق من دعم الحذف الناعم (Soft Delete) والاسترجاع في المسار."""
    wf = Workflow(
        name="مسار المبيعات",
        trigger_type=WorkflowTriggerType.DEAL_STAGE_CHANGED,
        is_deleted=False,
    )
    assert wf.is_deleted is False
    assert wf.deleted_at is None

    wf.soft_delete()
    assert wf.is_deleted is True
    assert wf.deleted_at is not None

    wf.restore()
    assert wf.is_deleted is False
    assert wf.deleted_at is None


def test_workflow_run_and_step_logs():
    """التحقق من إنشاء جلسة تشغيل وتتبع الخطوات وسياق البيانات."""
    wf = Workflow(
        name="مسار الترحيب بالعملاء",
        trigger_type=WorkflowTriggerType.CONTACT_CREATED,
    )

    run = WorkflowRun(
        workflow=wf,
        status=WorkflowRunStatus.RUNNING,
        current_node_id="node_welcome_email",
        context_data={"contact_name": "سارة", "source": "whatsapp"},
    )

    assert run.workflow == wf
    assert run.status == WorkflowRunStatus.RUNNING
    assert run.current_node_id == "node_welcome_email"
    assert run.context_data["contact_name"] == "سارة"

    # إضافة سجل خطوة
    log = WorkflowStepLog(
        run=run,
        node_id="node_welcome_email",
        node_type="action",
        action_name="send_email",
        input_data={"to": "sara@example.com"},
        output_data={"status_code": 200, "message_id": "msg_123"},
        status=WorkflowStepStatus.SUCCESS,
    )

    assert log.run == run
    assert log.status == WorkflowStepStatus.SUCCESS
    assert log.action_name == "send_email"
    assert "WorkflowStepLog" in repr(log)
