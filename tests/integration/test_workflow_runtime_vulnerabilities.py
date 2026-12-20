"""tests/integration/test_workflow_runtime_vulnerabilities.py
اختبارات التحصين المعماري والتشغيلي الشامل لمحرك مسارات العمل (Workflow Engine Hardened Suite):
1. إثبات منع ثغرة التفريع الخاطئ للشرط (False-Branch Fallthrough Prevention).
2. إثبات توثيق موعد الاستئناف الزمني الدقيق (resume_at) عند عقدة التأخير (Delay Node).
3. إثبات احترام مهمة المصالحة (Reconciliation Cron) لموعد الاستئناف وتخطي المسارات التي لم يحن وقتها.
4. إثبات استئناف المسارات التي تجاوزت المهلة مع هامش الأمان (15s) وتصفير resume_at لحماية العقد اللاحقة.
5. إثبات حارس عدم التكرار والتصادم (Concurrency & Idempotency Guard).
6. إثبات تداول مخرجات الويب هوك الخارجي (last_webhook.status) وتقييمها في الشروط التالية.
"""

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from nexuscrm.modules.workflows.engine import evaluate_condition, workflow_engine
from nexuscrm.modules.workflows.models import (
    Workflow,
    WorkflowRun,
    WorkflowRunStatus,
    WorkflowTriggerType,
)
from nexuscrm.workers.tasks import reconcile_waiting_workflows_task


@pytest.mark.asyncio
async def test_condition_false_branch_fallthrough_prevented():
    """
    1. التحقق من منع ثغرة السقوط الإجباري للفرع الإيجابي (False-Branch Fallthrough):
    إذا كان الشرط غير متحقق (False) ولم يقم المستخدم بتوصيل فرع False،
    يجب أن ترجع الدالة None لينتهي المسار بسلام، ويُحظر تماماً السقوط في فرع True!
    """
    cond_node = {
        "id": "cond_test",
        "type": "condition",
        "config": {"field": "deal.amount", "operator": "gt", "value": 10000},
        "on_true": "action_send_big_bonus",
        # on_false غير متصل (None)
    }
    graph = {
        "nodes": [
            cond_node,
            {"id": "action_send_big_bonus", "type": "action", "config": {"action": "send_email"}},
        ],
        "connections": [{"from": "cond_test", "to": "action_send_big_bonus", "output_index": 0}],
    }

    # الشرط غير متحقق (amount = 200 < 10000)
    ctx = {"deal": {"amount": 200}}
    cond_result = evaluate_condition(cond_node["config"], ctx)
    assert cond_result is False

    branch = "true" if cond_result else "false"
    next_node_id = workflow_engine.resolve_next_node_id(cond_node, graph, branch)

    # التحقق الحتمي: لا يتم تنفيذ action_send_big_bonus، بل ترجع None
    assert next_node_id is None, f"فشل التحصين! الدالة أرجعت {next_node_id} بدلاً من None!"


@pytest.mark.asyncio
async def test_delay_node_records_accurate_resume_at(db_session: AsyncSession):
    """
    2. التحقق من توثيق موعد الاستئناف الزمني الدقيق (resume_at) في جدول workflow_runs:
    عند وصول المسار لعقدة تأخير (مثلاً 5 دقائق)، يتم حفظ resume_at بدقة بالثانية.
    """
    test_wf = Workflow(
        name="مسار فحص توثيق موعد الاستئناف",
        trigger_type=WorkflowTriggerType.CONTACT_CREATED,
        workflow_graph={
            "nodes": [
                {"id": "t1", "type": "trigger", "next": "d1"},
                {
                    "id": "d1",
                    "type": "delay",
                    "config": {"minutes": 5, "delay_seconds": 300},
                    "next": "a1",
                },
                {"id": "a1", "type": "action", "config": {"action": "send_email"}, "next": None},
            ],
            "connections": [
                {"from": "t1", "to": "d1", "output_index": 0},
                {"from": "d1", "to": "a1", "output_index": 0},
            ],
        },
        is_active=True,
    )
    db_session.add(test_wf)
    await db_session.flush()

    run = WorkflowRun(
        workflow_id=test_wf.id,
        status=WorkflowRunStatus.RUNNING,
        context_data={"test_mode": False},
    )
    db_session.add(run)
    await db_session.flush()

    before_time = datetime.now(UTC)
    executed_run = await workflow_engine.execute_run(db_session, run.id, redis_pool=None)
    await db_session.refresh(executed_run)

    # التحقق من الحالة وحقل resume_at
    assert executed_run.status == WorkflowRunStatus.WAITING
    assert executed_run.resume_at is not None
    # يجب أن يكون موعد الاستئناف بعد 5 دقائق تقريباً
    expected_resume = before_time + timedelta(seconds=300)
    time_diff = abs((executed_run.resume_at - expected_resume).total_seconds())
    assert time_diff < 5, f"فارق التوقيت غير دقيق: {time_diff} ثانية"


@pytest.mark.asyncio
async def test_reconciliation_cron_skips_future_delays(db_session: AsyncSession):
    """
    3. التحقق من أن مهمة المصالحة الدورية تتخطى المسارات المعلقة في المستقبل:
    إذا كانت مدة الانتظار تنتهي بعد ساعة، فلا يجوز لمهمة الـ Cron إيقاظها قبل وقتها!
    """
    future_time = datetime.now(UTC) + timedelta(hours=1)
    test_wf = Workflow(
        name="مسار فحص تخطي المستقبل",
        trigger_type=WorkflowTriggerType.CONTACT_CREATED,
        workflow_graph={
            "nodes": [{"id": "t1", "type": "trigger", "next": "a1"}],
            "connections": [],
        },
        is_active=True,
    )
    db_session.add(test_wf)
    await db_session.flush()

    run = WorkflowRun(
        workflow_id=test_wf.id,
        status=WorkflowRunStatus.WAITING,
        current_node_id="a1",
        resume_at=future_time,
        context_data={"test_mode": False},
    )
    db_session.add(run)
    await db_session.commit()

    # تشغيل مهمة المصالحة باستخدام نفس محرك جلسة الاختبار لمنع تضارب الـ Event Loop
    from sqlalchemy.ext.asyncio import async_sessionmaker

    test_session_factory = async_sessionmaker(db_session.bind, expire_on_commit=False)
    mock_ctx = {"session_factory": test_session_factory, "redis": None}
    await reconcile_waiting_workflows_task(mock_ctx)

    # التحقق: لم يتم استرداد المسار المستقبلي
    await db_session.refresh(run)
    assert run.status == WorkflowRunStatus.WAITING
    assert run.resume_at == future_time


@pytest.mark.asyncio
async def test_reconciliation_cron_resumes_expired_delays_and_clears_resume_at(
    db_session: AsyncSession,
):
    """
    4. التحقق من استئناف المسارات المنتهية مع هامش الأمان وتصفير resume_at:
    عند انقضاء المهلة وهامش الـ 15 ثانية، تستأنف مهمة المصالحة المسار وتقوم بتصفير resume_at = None
    حتى لا يؤثر على أي عقدة تأخير تالية في نفس المسار.
    """
    expired_time = datetime.now(UTC) - timedelta(seconds=30)
    test_wf = Workflow(
        name="مسار فحص الاستئناف المنتهي",
        trigger_type=WorkflowTriggerType.CONTACT_CREATED,
        workflow_graph={
            "nodes": [
                {"id": "t1", "type": "trigger", "next": "a1"},
                {"id": "a1", "type": "action", "config": {"action": "send_email"}, "next": None},
            ],
            "connections": [{"from": "t1", "to": "a1", "output_index": 0}],
        },
        is_active=True,
    )
    db_session.add(test_wf)
    await db_session.flush()

    run = WorkflowRun(
        workflow_id=test_wf.id,
        status=WorkflowRunStatus.WAITING,
        current_node_id="a1",
        resume_at=expired_time,
        context_data={"test_mode": False},
    )
    db_session.add(run)
    await db_session.commit()

    # تشغيل مهمة المصالحة باستخدام نفس محرك جلسة الاختبار لمنع تضارب الـ Event Loop
    from sqlalchemy.ext.asyncio import async_sessionmaker

    test_session_factory = async_sessionmaker(db_session.bind, expire_on_commit=False)
    mock_ctx = {"session_factory": test_session_factory, "redis": None}
    res = await reconcile_waiting_workflows_task(mock_ctx)
    assert res["reconciled_count"] >= 1

    await db_session.refresh(run)
    assert run.status == WorkflowRunStatus.COMPLETED
    assert run.resume_at is None, "حقل resume_at لم يتم تصفيره بعد الاستئناف!"


@pytest.mark.asyncio
async def test_resume_delayed_workflow_idempotent_guard(db_session: AsyncSession):
    """
    5. التحقق من حارس عدم التكرار (Idempotency Guard):
    إذا تم استدعاء resume_delayed_workflow لمسار غير معلق (RUNNING أو COMPLETED)،
    يخرج المحرك فوراً دون تنفيذ أي خطوة مكررة.
    """
    test_wf = Workflow(
        name="مسار فحص حارس التكرار",
        trigger_type=WorkflowTriggerType.CONTACT_CREATED,
        workflow_graph={
            "nodes": [{"id": "t1", "type": "trigger", "next": None}],
            "connections": [],
        },
        is_active=True,
    )
    db_session.add(test_wf)
    await db_session.flush()

    run = WorkflowRun(
        workflow_id=test_wf.id,
        status=WorkflowRunStatus.COMPLETED,
        current_node_id="t1",
        context_data={"test_mode": False},
    )
    db_session.add(run)
    await db_session.commit()

    # استدعاء الاستئناف
    result_run = await workflow_engine.resume_delayed_workflow(db_session, run_id=run.id)
    assert result_run.status == WorkflowRunStatus.COMPLETED


@pytest.mark.asyncio
async def test_webhook_response_available_in_next_condition(db_session: AsyncSession):
    """
    6. التحقق من حفظ مخرجات الويب هوك تحت last_webhook وإمكانية قراءتها في الشروط التالية:
    - فحص المسار النقطي: last_webhook.status و last_webhook.body.status
    - فحص الاختصار: webhook.status
    """
    context = {
        "last_webhook": {
            "status": 200,
            "status_code": 200,
            "body": {"approved": True, "score": 95},
        }
    }

    # 1. فحص كود الحالة عبر last_webhook.status
    cond_status = {"field": "last_webhook.status", "operator": "equals", "value": 200}
    assert evaluate_condition(cond_status, context) is True

    # 2. فحص كود الحالة عبر الاختصار webhook.status
    cond_short = {"field": "webhook.status", "operator": "equals", "value": 200}
    assert evaluate_condition(cond_short, context) is True

    # 3. فحص الحقول المتداخلة داخل جسم الاستجابة
    cond_nested = {"field": "last_webhook.body.approved", "operator": "equals", "value": True}
    assert evaluate_condition(cond_nested, context) is True

    cond_score = {"field": "last_webhook.body.score", "operator": "gte", "value": 90}
    assert evaluate_condition(cond_score, context) is True
