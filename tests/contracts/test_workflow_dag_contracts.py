"""Contract tests for workflow DAG validation, cycle detection, and execution runs."""

import os
import re
import uuid
from datetime import UTC, datetime
from unittest.mock import MagicMock

import jinja2
import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from nexuscrm.core.config import settings
from nexuscrm.core.security import create_access_token
from nexuscrm.core.templates import templates
from nexuscrm.modules.auth.models import User, UserRole
from nexuscrm.modules.contacts.models import Contact, ContactSource, ContactStage
from nexuscrm.modules.workflows.engine import evaluate_condition
from nexuscrm.modules.workflows.models import (
    Workflow,
    WorkflowRun,
    WorkflowRunStatus,
    WorkflowStepLog,
    WorkflowStepStatus,
    WorkflowTriggerType,
)
from nexuscrm.modules.workflows.repository import workflow_repository
from nexuscrm.modules.workflows.router import TRIGGER_METADATA
from nexuscrm.modules.workflows.schemas import WorkflowFilter
from nexuscrm.modules.workflows.service import workflow_service
from nexuscrm.modules.workflows.validator import WorkflowGraphValidator

# =============================================================================
# FIXTURES
# =============================================================================


@pytest.fixture
async def test_admin_user(db_session: AsyncSession) -> User:
    user = User(
        email=f"admin_{uuid.uuid4().hex[:8]}@nexuscrm.com",
        hashed_password="hashed_pw_test",
        full_name="Workflow Admin",
        role=UserRole.ADMIN,
        is_active=True,
    )
    db_session.add(user)
    await db_session.flush()
    await db_session.refresh(user)
    return user


@pytest.fixture
def admin_client(client: AsyncClient, test_admin_user: User) -> AsyncClient:
    token = create_access_token(subject=test_admin_user.id)
    client.cookies.set(settings.COOKIE_NAME, token)
    return client


@pytest.fixture
def agent_client(client: AsyncClient, test_user: User) -> AsyncClient:
    token = create_access_token(subject=test_user.id)
    client.cookies.set(settings.COOKIE_NAME, token)
    return client


@pytest.fixture
async def sample_contact(db_session: AsyncSession) -> Contact:
    contact = Contact(
        name=f"عميل مسار عمل {uuid.uuid4().hex[:6]}",
        email=f"workflow_{uuid.uuid4().hex[:8]}@example.com",
        phone="0501234567",
        stage=ContactStage.LEAD,
        source=ContactSource.WEBSITE,
        is_deleted=False,
    )
    db_session.add(contact)
    await db_session.flush()
    await db_session.refresh(contact)
    return contact


@pytest.fixture
async def sample_workflow(db_session: AsyncSession, test_admin_user: User) -> Workflow:
    wf = Workflow(
        name=f"مسار ترحيبي تجريبي {uuid.uuid4().hex[:6]}",
        description="مسار عمل تدقيقي لإرسال ترحيب بالعملاء الجدد",
        trigger_type=WorkflowTriggerType.CONTACT_CREATED,
        trigger_config={},
        workflow_graph={
            "nodes": [
                {
                    "id": "node_trigger",
                    "type": "trigger",
                    "name": "بداية المسار",
                    "config": {},
                    "next": "node_action_1",
                },
                {
                    "id": "node_action_1",
                    "type": "action",
                    "name": "إرسال إيميل",
                    "config": {"action": "send_email", "subject": "أهلاً بك"},
                    "next": None,
                },
            ]
        },
        is_active=False,
        created_by_user_id=test_admin_user.id,
    )
    db_session.add(wf)
    await db_session.flush()
    await db_session.refresh(wf)
    return wf


# =============================================================================
# TIER 1: STRICT JINJA2 TEMPLATE RENDERING
# =============================================================================


def test_tier1_strict_jinja2_rendering_workflows_templates():
    """التحقق من خلو جميع قوالب موديول مسارات العمل من أي متغيرات مفقودة تحت StrictUndefined."""
    strict_env = jinja2.Environment(
        loader=templates.env.loader,
        undefined=jinja2.StrictUndefined,
        autoescape=True,
    )
    for name, func in templates.env.globals.items():
        strict_env.globals[name] = func
    for name, func in templates.env.filters.items():
        strict_env.filters[name] = func

    mock_admin = User(
        id=1,
        email="admin_wf@example.com",
        full_name="مدير المسارات",
        role=UserRole.ADMIN,
        is_active=True,
    )
    mock_workflow = Workflow(
        id=101,
        name="مسار تنبيه السلات المتروكة",
        description="إرسال إشعار فوري وتحديث حالة العميل",
        trigger_type=WorkflowTriggerType.WEBHOOK_RECEIVED,
        trigger_config={"field": "cart.total", "operator": "gt", "value": 100},
        workflow_graph={
            "nodes": [
                {
                    "id": "node_trigger",
                    "type": "trigger",
                    "name": "بداية",
                    "config": {},
                    "next": "node_cond",
                },
                {
                    "id": "node_cond",
                    "type": "condition",
                    "name": "فحص السلة",
                    "config": {"field": "cart.total", "operator": "gt", "value": 100},
                    "on_true": "node_act",
                    "on_false": None,
                },
                {
                    "id": "node_act",
                    "type": "action",
                    "name": "واتساب",
                    "config": {"action": "send_whatsapp"},
                    "next": None,
                },
            ]
        },
        is_active=False,
        is_deleted=False,
        created_at=datetime.now(UTC),
    )
    mock_workflow.created_by = mock_admin

    mock_run = WorkflowRun(
        id=555,
        workflow_id=mock_workflow.id,
        contact_id=1,
        status=WorkflowRunStatus.COMPLETED,
        current_node_id=None,
        context_data={"cart": {"total": 250}},
        error_message=None,
        created_at=datetime.now(UTC),
        completed_at=datetime.now(UTC),
    )
    mock_run.workflow = mock_workflow

    mock_step_log = WorkflowStepLog(
        id=9001,
        workflow_run_id=mock_run.id,
        node_id="node_cond",
        node_type="condition",
        action_name="فحص السلة",
        input_data={"cart": {"total": 250}},
        output_data={"result": True},
        status=WorkflowStepStatus.SUCCESS,
        error_message=None,
        executed_at=datetime.now(UTC),
    )

    mock_request = MagicMock()
    mock_request.url.path = "/workflows"
    mock_request.query_params = {}
    mock_request.headers = {}
    mock_request.state = MagicMock()

    # 1. workflows/list.html
    tmpl_list = strict_env.get_template("workflows/list.html")
    html_list = tmpl_list.render(
        request=mock_request,
        current_user=mock_admin,
        workflows=[mock_workflow],
        total_count=1,
        total_active=0,
        total_deleted=0,
        recent_runs=[mock_run],
        page=1,
        limit=20,
        total_pages=1,
        view_deleted=False,
        search="",
        current_trigger="",
        trigger_metadata=TRIGGER_METADATA,
        trigger_types=list(WorkflowTriggerType),
    )
    assert "مسار تنبيه السلات المتروكة" in html_list
    assert "مُتابِع" in html_list or "Mutabi" in html_list

    # 2. workflows/partials/workflow_table.html
    tmpl_table = strict_env.get_template("workflows/partials/workflow_table.html")
    html_table = tmpl_table.render(
        request=mock_request,
        workflows=[mock_workflow],
        total_count=1,
        total_pages=1,
        page=1,
        view_deleted=False,
        search="",
        current_trigger="",
        trigger_metadata=TRIGGER_METADATA,
    )
    assert "workflows-table-container" in html_table
    assert "مسار تنبيه السلات المتروكة" in html_table

    # 3. workflows/partials/workflow_row.html
    tmpl_row = strict_env.get_template("workflows/partials/workflow_row.html")
    html_row = tmpl_row.render(
        workflow=mock_workflow,
        trigger_metadata=TRIGGER_METADATA,
        current_user=mock_admin,
    )
    assert f"workflow-row-{mock_workflow.id}" in html_row
    assert "معطل" in html_row

    # 4. workflows/partials/workflow_modal.html
    tmpl_modal = strict_env.get_template("workflows/partials/workflow_modal.html")
    html_modal = tmpl_modal.render(
        request=mock_request,
        current_user=mock_admin,
        workflow=None,
        trigger_types=list(WorkflowTriggerType),
        trigger_metadata=TRIGGER_METADATA,
    )
    assert "workflow-create-form" in html_modal
    assert 'hx-disabled-elt="this"' in html_modal

    # 5. workflows/partials/run_detail_modal.html
    tmpl_run_detail = strict_env.get_template("workflows/partials/run_detail_modal.html")
    html_run_detail = tmpl_run_detail.render(
        request=mock_request,
        current_user=mock_admin,
        run=mock_run,
        workflow=mock_workflow,
        step_logs=[mock_step_log],
        run_statuses=WorkflowRunStatus,
        step_statuses=WorkflowStepStatus,
    )
    assert "جلسة تشغيل #555" in html_run_detail
    assert "اكتملت بنجاح" in html_run_detail
    assert "فحص السلة" in html_run_detail

    # 6. workflows/builder.html
    tmpl_builder = strict_env.get_template("workflows/builder.html")
    html_builder = tmpl_builder.render(
        request=mock_request,
        current_user=mock_admin,
        workflow=mock_workflow,
        trigger_metadata=TRIGGER_METADATA,
        static_version="1.0",
    )
    assert "workflow-builder-data" in html_builder
    assert "لوحة الكانفاس" in html_builder

    # 7. workflows/run_live_viewer.html
    tmpl_live = strict_env.get_template("workflows/run_live_viewer.html")
    html_live = tmpl_live.render(
        request=mock_request,
        current_user=mock_admin,
        run=mock_run,
        workflow=mock_workflow,
        graph=mock_workflow.workflow_graph,
        step_logs=[
            {
                "id": mock_step_log.id,
                "node_id": mock_step_log.node_id,
                "node_type": mock_step_log.node_type,
                "action_name": mock_step_log.action_name,
                "status": mock_step_log.status.value,
                "input_data": mock_step_log.input_data,
                "output_data": mock_step_log.output_data,
                "error_message": mock_step_log.error_message,
                "created_at": "12:00:00",
            }
        ],
        run_statuses=WorkflowRunStatus,
        step_statuses=WorkflowStepStatus,
        static_version="1.0",
    )
    assert "live-runner-data" in html_live
    assert "Archify Live Flow" in html_live


# =============================================================================
# TIER 2: BACKEND INVARIANTS & ZERO LAZY LOADING
# =============================================================================


@pytest.mark.asyncio
async def test_tier2_zero_lazy_loading_and_soft_delete(
    db_session: AsyncSession,
    sample_workflow: Workflow,
    sample_contact: Contact,
):
    """التحقق من التحميل المسبق Eager Loading وانضباط الحذف الناعم في مستودع المسارات."""
    # إنشاء جلسة تشغيل وسجل خطوات
    run = await workflow_repository.create_run(
        db_session,
        workflow_id=sample_workflow.id,
        contact_id=sample_contact.id,
        context_data={"test": True},
    )
    await workflow_repository.log_step(
        db_session,
        run_id=run.id,
        node_id="node_trigger",
        node_type="trigger",
        action_name="البداية",
        input_data={"test": True},
        output_data={"ok": True},
    )

    run_id = run.id
    # التحقق من تسجيل الخطوة عبر المستودع
    step_logs = await workflow_repository.list_step_logs(db_session, run_id)
    assert len(step_logs) == 1
    assert step_logs[0].node_id == "node_trigger"

    # جلب الجلسة والتحقق من أن workflow و contact محملة مسبقاً (Zero Lazy Loading)
    fetched_run = await workflow_repository.get_run_by_id(db_session, run_id)
    assert fetched_run is not None
    assert fetched_run.workflow.id == sample_workflow.id
    assert fetched_run.contact is not None
    assert fetched_run.contact.id == sample_contact.id

    # الحذف الناعم للمسار
    await workflow_repository.soft_delete_workflow(db_session, sample_workflow)

    # التحقق من أن get_by_id يتجاهله افتراضياً
    deleted_check = await workflow_repository.get_by_id(db_session, sample_workflow.id)
    assert deleted_check is None

    # التحقق من أن list_active_by_trigger يتجاهل المحذوفات
    active_by_trig = await workflow_repository.list_active_by_trigger(
        db_session, sample_workflow.trigger_type
    )
    assert sample_workflow.id not in [w.id for w in active_by_trig]

    # استرجاع المسار
    restored = await workflow_repository.restore_workflow(db_session, sample_workflow)
    assert restored.is_deleted is False


# =============================================================================
# TIER 3: DAG VALIDATION, DRAFT-FIRST, CONDITIONS & TEST-RUN
# =============================================================================


def test_tier3_3_color_dfs_dag_cycle_detection():
    """التحقق الجراحي من كشف الحلقات التكرارية (3-Color DFS) والعقد غير القابلة للوصول والتوصيل الذاتي."""
    # 1. التوصيل الذاتي المباشر (Self Loop)
    self_loop_graph = {
        "nodes": [
            {"id": "node_1", "type": "trigger", "next": "node_1"},
        ]
    }
    is_valid, errors = WorkflowGraphValidator.validate(self_loop_graph)
    assert is_valid is False
    assert any("Self-Loop" in e or "موصولة بنفسها" in e for e in errors)

    # 2. حلقة غير مباشرة عبر عدة عقد (Multi-hop Indirect Cycle: A -> B -> C -> A)
    cycle_graph = {
        "nodes": [
            {"id": "node_trigger", "type": "trigger", "next": "node_a"},
            {"id": "node_a", "type": "action", "next": "node_b"},
            {"id": "node_b", "type": "action", "next": "node_c"},
            {"id": "node_c", "type": "action", "next": "node_a"},  # الحلقة تعود لـ node_a
        ]
    }
    is_valid, errors = WorkflowGraphValidator.validate(cycle_graph)
    assert is_valid is False
    assert any("Cycle Detected" in e or "حلقة تكرارية" in e for e in errors)

    # 3. عقدة مشغل تستقبل اتصالاً وارداً
    incoming_to_trigger = {
        "nodes": [
            {"id": "node_trigger", "type": "trigger", "next": "node_a"},
            {"id": "node_a", "type": "action", "next": "node_trigger"},
        ]
    }
    is_valid, errors = WorkflowGraphValidator.validate(incoming_to_trigger)
    assert is_valid is False
    assert any("لا يمكن أن تتلقى أي اتصالات واردة" in e for e in errors)

    # 4. عقدة معزولة غير قابلة للوصول (Unreachable Orphan Node)
    orphan_graph = {
        "nodes": [
            {"id": "node_trigger", "type": "trigger", "next": "node_a"},
            {"id": "node_a", "type": "action", "next": None},
            {"id": "node_orphan", "type": "action", "next": None},
        ]
    }
    is_valid, errors = WorkflowGraphValidator.validate(orphan_graph)
    assert is_valid is False
    assert any("غير قابلة للوصول" in e or "node_orphan" in e for e in errors)

    # 5. تكرار معرفات العقد
    dup_graph = {
        "nodes": [
            {"id": "node_1", "type": "trigger", "next": "node_2"},
            {"id": "node_2", "type": "action", "next": None},
            {"id": "node_2", "type": "action", "next": None},
        ]
    }
    is_valid, errors = WorkflowGraphValidator.validate(dup_graph)
    assert is_valid is False
    assert any("تكرار في معرف العقدة" in e for e in errors)

    # 6. مخطط سليم متفرع (Valid Branching DAG)
    valid_branching = {
        "nodes": [
            {"id": "node_trigger", "type": "trigger", "next": "node_cond"},
            {
                "id": "node_cond",
                "type": "condition",
                "on_true": "node_true",
                "on_false": "node_false",
            },
            {"id": "node_true", "type": "action", "next": None},
            {"id": "node_false", "type": "action", "next": None},
        ]
    }
    is_valid, errors = WorkflowGraphValidator.validate(valid_branching)
    assert is_valid is True
    assert len(errors) == 0


@pytest.mark.asyncio
async def test_tier3_update_workflow_graph_api_rejection_of_cycles(
    admin_client: AsyncClient,
    sample_workflow: Workflow,
):
    """التحقق من رفض الخادم لتحديث المخطط الشبكي إذا احتوى على حلقة تكرارية بكود 422 ورسالة عربية."""
    cycle_graph = {
        "nodes": [
            {"id": "node_trigger", "type": "trigger", "next": "node_1"},
            {"id": "node_1", "type": "action", "next": "node_2"},
            {"id": "node_2", "type": "action", "next": "node_1"},
        ]
    }
    resp = await admin_client.put(
        f"/workflows/{sample_workflow.id}/graph",
        json={"workflow_graph": cycle_graph},
    )
    assert resp.status_code == 422
    data = resp.json()
    assert "DAG Validation Failed" in data["detail"]["message"]
    assert any("Cycle Detected" in err for err in data["detail"]["errors"])


@pytest.mark.asyncio
async def test_tier3_draft_first_on_create_and_toggle(
    admin_client: AsyncClient,
    db_session: AsyncSession,
):
    """التحقق من مبدأ Draft-First: المسار الجديد يُنشأ معطلاً (is_active=False) حتى يتم تفعيله يدوياً."""
    resp = await admin_client.post(
        "/workflows",
        headers={"HX-Request": "true"},
        data={
            "name": f"مسار مسودة {uuid.uuid4().hex[:6]}",
            "description": "تجربة مبدأ المسودة أولاً",
            "trigger_type": "contact.created",
        },
    )
    assert resp.status_code == 204
    assert "workflowSaved" in resp.headers.get("HX-Trigger", "")

    # فحص أحدث مسار في قاعدة البيانات
    items, total = await workflow_service.list_workflows(
        db_session, WorkflowFilter(limit=1, skip=0)
    )
    assert total > 0
    new_wf = items[0]
    assert new_wf.is_active is False  # تم الإنشاء كمسودة معطلة (Draft-First)

    # تفعيل المسار بزر Toggle
    toggle_resp = await admin_client.patch(f"/workflows/{new_wf.id}/toggle")
    assert toggle_resp.status_code == 200
    assert "نشط" in toggle_resp.text

    # إعادة التبديل للإيقاف
    toggle_resp_2 = await admin_client.patch(f"/workflows/{new_wf.id}/toggle")
    assert toggle_resp_2.status_code == 200
    assert "معطل" in toggle_resp_2.text


def test_tier3_condition_evaluation_engine():
    """التحقق من محرك تقييم الشروط المنطقية للتفرع."""
    context = {
        "contact": {"stage": "lead", "score": 85},
        "order": {"total": 450, "items": ["laptop", "mouse"]},
    }

    # 1. المساواة
    assert (
        evaluate_condition(
            {"field": "contact.stage", "operator": "equals", "value": "lead"}, context
        )
        is True
    )
    assert (
        evaluate_condition(
            {"field": "contact.stage", "operator": "equals", "value": "won"}, context
        )
        is False
    )

    # 2. التضمين في قائمة (in / contains)
    assert (
        evaluate_condition(
            {"field": "order.items", "operator": "contains", "value": "laptop"}, context
        )
        is True
    )
    assert (
        evaluate_condition(
            {"field": "order.items", "operator": "contains", "value": "keyboard"}, context
        )
        is False
    )

    # 3. الفراغ وعدم الفراغ
    assert evaluate_condition({"field": "contact.phone", "operator": "is_empty"}, context) is True
    assert evaluate_condition({"field": "order.total", "operator": "is_not_empty"}, context) is True


@pytest.mark.asyncio
async def test_tier3_trigger_test_run_endpoint(
    admin_client: AsyncClient,
    sample_workflow: Workflow,
    sample_contact: Contact,
):
    """التحقق من إطلاق جلسة تشغيل تجريبية لحظية عبر POST /workflows/{id}/test-run وعرض سجل الخطوات."""
    resp = await admin_client.post(f"/workflows/{sample_workflow.id}/test-run")
    assert resp.status_code == 200
    assert "جلسة تشغيل #" in resp.text
    assert "سجل تنفيذ الخطوات" in resp.text


@pytest.mark.asyncio
async def test_tier3_default_builder_endpoint_creates_draft_without_error(
    admin_client: AsyncClient,
):
    """التحقق من عمل مسار GET /workflows/builder بنجاح حتى لو كانت قاعدة البيانات فارغة."""
    resp = await admin_client.get("/workflows/builder", follow_redirects=False)
    assert resp.status_code in (302, 303)
    assert "/workflows/" in resp.headers["location"]
    assert "/builder" in resp.headers["location"]


# =============================================================================
# TIER 4: UX CONTRACT, PURE SVG & ZERO UNICODE EMOJIS
# =============================================================================


def test_tier4_zero_unicode_emojis_in_workflows_templates_and_code():
    """التحقق الصارم من خلو موديول وقوالب مسارات العمل من الـ Emojis النصية."""
    emoji_pattern = re.compile(r"[\U00010000-\U0010ffff]")

    targets = [
        "src/nexuscrm/templates/workflows",
        "src/nexuscrm/modules/workflows",
    ]

    found_emojis = []
    for target in targets:
        for root, _, files in os.walk(target):
            if "__pycache__" in root:
                continue
            for file in files:
                if file.endswith((".html", ".py")):
                    filepath = os.path.join(root, file)
                    with open(filepath, encoding="utf-8", errors="ignore") as f:
                        for line_no, line in enumerate(f, 1):
                            matches = emoji_pattern.findall(line)
                            if matches:
                                found_emojis.append((filepath, line_no, matches, line.strip()))

    assert len(found_emojis) == 0, f"تم اكتشاف إيموجي نصي في ملفات مسارات العمل: {found_emojis}"


def test_tier4_double_submit_protection_and_arabic_rtl_in_forms():
    """التحقق من وجود حماية التكرار hx-disabled-elt='this' في أزرار الحفظ والإرسال."""
    modal_path = "src/nexuscrm/templates/workflows/partials/workflow_modal.html"
    with open(modal_path, encoding="utf-8") as f:
        content = f.read()

    assert 'hx-disabled-elt="this"' in content
    assert 'id="btn-save-workflow"' in content

    builder_path = "src/nexuscrm/templates/workflows/builder.html"
    with open(builder_path, encoding="utf-8") as f:
        builder_content = f.read()

    assert "hx-disabled-elt" in builder_content
