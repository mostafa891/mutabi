"""
NexusCRM — Strict Architectural Hardening Tests for Workflow Engine & Builder
اختبارات التحصين المعماري الصارم لمحرك الأتمتة ولوحة الرسم التفاعلية (/workflows)
وفق مصفوفة الخيار (ب) والوضع الصارم (Strict Mode).
"""

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from nexuscrm.core.config import settings
from nexuscrm.core.security import create_access_token, is_safe_webhook_url
from nexuscrm.modules.auth.models import User, UserRole
from nexuscrm.modules.workflows.models import (
    Workflow,
    WorkflowTriggerType,
)
from nexuscrm.modules.workflows.repository import workflow_repository
from nexuscrm.modules.workflows.schemas import WorkflowCreate
from nexuscrm.modules.workflows.service import workflow_service


@pytest.fixture
async def sample_workflow(db_session: AsyncSession, test_user: User) -> Workflow:
    """إنشاء مسار عمل نموذجي للاختبار."""
    initial_graph = {
        "nodes": [
            {
                "id": "node_trigger",
                "type": "trigger",
                "name": "مشغل البداية",
                "next": "node_action",
            },
            {
                "id": "node_action",
                "type": "action",
                "name": "إرسال إشعار",
                "next": None,
                "config": {"action": "send_email"},
            },
        ]
    }
    wf_create = WorkflowCreate(
        name="مسار التحصين النموذجي",
        trigger_type=WorkflowTriggerType.CONTACT_CREATED,
        workflow_graph=initial_graph,
        is_active=True,
    )
    wf = await workflow_repository.create_workflow(db_session, wf_create, user_id=test_user.id)
    await db_session.commit()
    return wf


# ==============================================================================
# 1. اختبارات الصلاحيات الصارمة (Strict RBAC Governance)
# ==============================================================================


@pytest.mark.asyncio
async def test_agent_forbidden_from_workflow_mutations(
    client: AsyncClient, test_user: User, sample_workflow: Workflow
):
    """
    التحقق الصارم من أن حساب المندوب العادي (AGENT) يُمنع بكود 403 Forbidden
    من كافة عمليات التعديل أو الحذف أو التفعيل أو التشغيل التجريبي.
    """
    test_user.role = UserRole.AGENT
    token = create_access_token(subject=test_user.id)
    client.cookies.set(settings.COOKIE_NAME, token)

    # 1. منع فتح مودال الإنشاء
    resp_new = await client.get("/workflows/new")
    assert resp_new.status_code == 403

    # 2. منع إنشاء مسار جديد
    resp_create = await client.post(
        "/workflows", data={"name": "مسار غير مصرح", "trigger_type": "contact.created"}
    )
    assert resp_create.status_code == 403

    # 3. منع تبديل التفعيل (Toggle Active)
    resp_toggle = await client.patch(f"/workflows/{sample_workflow.id}/toggle")
    assert resp_toggle.status_code == 403

    # 4. منع حذف المسار (Delete)
    resp_delete = await client.delete(f"/workflows/{sample_workflow.id}")
    assert resp_delete.status_code == 403

    # 5. منع إطلاق تشغيل تجريبي (Test Run)
    resp_test = await client.post(f"/workflows/{sample_workflow.id}/test-run")
    assert resp_test.status_code == 403

    # 6. منع تعديل المخطط الشبكي للعقد (Update Graph)
    resp_graph = await client.put(
        f"/workflows/{sample_workflow.id}/graph",
        json={"workflow_graph": sample_workflow.workflow_graph},
    )
    assert resp_graph.status_code == 403


@pytest.mark.asyncio
async def test_admin_allowed_workflow_mutations(
    client: AsyncClient, test_user: User, sample_workflow: Workflow
):
    """
    التحقق من أن حساب المدير (ADMIN) يمتلك كامل الصلاحيات لتعديل وإدارة مسارات العمل.
    """
    test_user.role = UserRole.ADMIN
    token = create_access_token(subject=test_user.id)
    client.cookies.set(settings.COOKIE_NAME, token)

    # 1. فتح مودال الإنشاء
    resp_new = await client.get("/workflows/new")
    assert resp_new.status_code == 200

    # 2. تبديل التفعيل (Toggle Active)
    resp_toggle = await client.patch(f"/workflows/{sample_workflow.id}/toggle")
    assert resp_toggle.status_code == 200
    assert "workflow-row-" in resp_toggle.text

    # 3. حفظ مخطط شبكي سليم
    valid_graph = {
        "nodes": [
            {"id": "t1", "type": "trigger", "name": "بداية", "next": "a1"},
            {
                "id": "a1",
                "type": "action",
                "name": "إجراء",
                "next": None,
                "config": {"action": "send_email"},
            },
        ]
    }
    resp_graph = await client.put(
        f"/workflows/{sample_workflow.id}/graph",
        json={"workflow_graph": valid_graph},
    )
    assert resp_graph.status_code == 200
    assert resp_graph.json()["status"] == "success"


# ==============================================================================
# 2. اختبارات التحصين ضد ثغرات SSRF وحماية الويب هوك الصادر
# ==============================================================================


def test_ssrf_guard_blocks_private_and_container_hosts():
    """
    التحقق الصارم من حظر كافة العناوين المحلية والخاصة وأسماء حاويات Docker الداخلية (SSRF Mitigation).
    """
    blocked_urls = [
        "http://127.0.0.1:8000/api/internal",
        "http://localhost:6379",
        "http://192.168.1.100/admin",
        "http://10.0.0.1/credentials",
        "http://172.18.0.5:5432/db",
        "http://169.254.169.254/latest/meta-data/",
        "http://redis:6379",
        "http://db:5432",
        "http://postgres:5432",
        "http://caddy:80",
        "http://mailpit:8025",
        "http://nexus_db:5432",
        "http://metadata.google.internal/computeMetadata/v1/",
    ]
    for url in blocked_urls:
        is_safe, reason = is_safe_webhook_url(url)
        assert is_safe is False, f"يجب حظر الرابط الأمني الخطير: {url}"
        assert len(reason) > 0


# ==============================================================================
# 3. اختبارات منع الحلقات المتداخلة (Cross-Workflow Ping-Pong Loop Guard)
# ==============================================================================


@pytest.mark.asyncio
async def test_cross_workflow_depth_limit_stops_infinite_cascade(
    db_session: AsyncSession, sample_workflow: Workflow
):
    """
    التحقق من إيقاف تشغيل المسارات فور وصول عمق السلسلة المترابطة (_automation_depth >= 3)
    لمنع الحلقات اللانهائية بين مسارات العمل المختلفة.
    """
    # 1. عند عمق 3: يجب الإيقاف الفوري دون إنشاء جلسات تشغيل
    runs_stopped = await workflow_service.dispatch_event(
        db=db_session,
        trigger_type=WorkflowTriggerType.CONTACT_CREATED,
        payload={"_automation_depth": 3, "contact_id": 10},
    )
    assert len(runs_stopped) == 0

    # 2. عند عمق أقل من 3: يُنشئ جلسة تشغيل ويرقي العداد للخطوة القادمة
    runs_allowed = await workflow_service.dispatch_event(
        db=db_session,
        trigger_type=WorkflowTriggerType.CONTACT_CREATED,
        payload={"_automation_depth": 0, "contact_id": 10},
    )
    assert len(runs_allowed) >= 1
    sample_run = next(r for r in runs_allowed if r.workflow_id == sample_workflow.id)
    assert sample_run.context_data["_automation_depth"] == 1
    assert sample_workflow.id in sample_run.context_data["_executed_workflow_ids"]


@pytest.mark.asyncio
async def test_cross_workflow_reentrant_loop_guard(
    db_session: AsyncSession, sample_workflow: Workflow
):
    """
    التحقق من تخطي المسار إذا كان معرفه مسجلاً مسبقاً في _executed_workflow_ids
    لمنع المسار أ من استدعاء ب الذي يستدعي أ مرة أخرى (A -> B -> A Re-entrancy).
    """
    runs = await workflow_service.dispatch_event(
        db=db_session,
        trigger_type=WorkflowTriggerType.CONTACT_CREATED,
        payload={
            "_automation_depth": 1,
            "_executed_workflow_ids": [sample_workflow.id],  # المسار مسجل مسبقاً في نفس السلسلة
            "contact_id": 10,
        },
    )
    # يجب ألا يُعاد تشغيل نفس المسار
    assert not any(r.workflow_id == sample_workflow.id for r in runs)


# ==============================================================================
# 4. اختبارات فحص النزاهة الهندسية للعقد المعلقة (Orphan Node Rejection)
# ==============================================================================


@pytest.mark.asyncio
async def test_unreachable_orphan_nodes_rejected_with_422(
    client: AsyncClient, test_user: User, sample_workflow: Workflow
):
    """
    التحقق من رفض حفظ أي مخطط يحتوي على عقد معلقة تائهة (Orphan Nodes) بكود 422
    مع إرجاع رسالة خطأ واضحة باللغة العربية.
    """
    test_user.role = UserRole.ADMIN
    token = create_access_token(subject=test_user.id)
    client.cookies.set(settings.COOKIE_NAME, token)

    orphan_graph = {
        "nodes": [
            {"id": "t1", "type": "trigger", "name": "بداية", "next": "a1"},
            {
                "id": "a1",
                "type": "action",
                "name": "إجراء متصل",
                "next": None,
                "config": {"action": "send_email"},
            },
            {
                "id": "orphan_ghost",
                "type": "action",
                "name": "عقدة تائهة معلقة",
                "next": None,
                "config": {"action": "send_email"},
            },
        ]
    }
    resp = await client.put(
        f"/workflows/{sample_workflow.id}/graph",
        json={"workflow_graph": orphan_graph},
    )
    assert resp.status_code == 422
    detail = resp.json()["detail"]
    assert "فشل التحقق من صحة مخطط المسار" in detail["message"]
    assert any("توجد عقد غير متصلة بالمسار الرئيسي" in err for err in detail["errors"])
    assert any("orphan_ghost" in err for err in detail["errors"])


@pytest.mark.asyncio
async def test_cycles_rejected_with_422(
    client: AsyncClient, test_user: User, sample_workflow: Workflow
):
    """
    التحقق من رفض حفظ أي مخطط يحتوي على حلقة تكرارية مغلقة بكود 422.
    """
    test_user.role = UserRole.ADMIN
    token = create_access_token(subject=test_user.id)
    client.cookies.set(settings.COOKIE_NAME, token)

    cycle_graph = {
        "nodes": [
            {"id": "t1", "type": "trigger", "name": "بداية", "next": "a1"},
            {
                "id": "a1",
                "type": "action",
                "name": "إجراء 1",
                "next": "a2",
                "config": {"action": "send_email"},
            },
            {
                "id": "a2",
                "type": "action",
                "name": "إجراء 2",
                "next": "a1",
                "config": {"action": "send_email"},
            },
        ]
    }
    resp = await client.put(
        f"/workflows/{sample_workflow.id}/graph",
        json={"workflow_graph": cycle_graph},
    )
    assert resp.status_code == 422
    detail = resp.json()["detail"]
    assert any("اكتشاف حلقة تكرارية لانهائية" in err for err in detail["errors"])
