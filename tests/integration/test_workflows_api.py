"""اختبارات تكامل مسارات وواجهات الـ Workflows (API & UI Contract Tests)."""

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from nexuscrm.core.config import settings
from nexuscrm.core.security import create_access_token
from nexuscrm.modules.auth.models import User, UserRole
from nexuscrm.modules.workflows.models import (
    WorkflowTriggerType,
)
from nexuscrm.modules.workflows.repository import workflow_repository
from nexuscrm.modules.workflows.schemas import WorkflowCreate


@pytest.fixture
def auth_client(client: AsyncClient, test_user: User) -> AsyncClient:
    """تجهيز عميل مصادق بصلاحيات مدير النظام (Admin) لاختبارات واجهات مسارات العمل."""
    test_user.role = UserRole.ADMIN
    token = create_access_token(subject=test_user.id)
    client.cookies.set(settings.COOKIE_NAME, token)
    return client


@pytest.mark.asyncio
async def test_get_workflows_page_html(auth_client: AsyncClient):
    """التحقق من تحميل الصفحة الكاملة لقائمة مسارات العمل بنجاح مع كافة المكونات."""
    response = await auth_client.get("/workflows")
    assert response.status_code == 200
    assert "text/html" in response.headers["content-type"]
    text = response.text
    assert "مسارات العمل الذكية" in text
    assert "workflows-table-container" in text
    assert "btn-open-new-workflow" in text
    assert "سلة المحذوفات" in text


@pytest.mark.asyncio
async def test_get_workflows_htmx_partial(auth_client: AsyncClient):
    """التحقق من استجابة الطلب الجزئي بـ HTMX لجدول المسارات فقط."""
    response = await auth_client.get("/workflows", headers={"HX-Request": "true"})
    assert response.status_code == 200
    assert "text/html" in response.headers["content-type"]
    text = response.text
    # يجب ألا يحتوي على وسم <html> الأساسي
    assert "<!DOCTYPE html>" not in text
    assert "workflows-table-container" in text


@pytest.mark.asyncio
async def test_create_workflow_validation(auth_client: AsyncClient):
    """التحقق من صحة التحقق عند إنشاء مسار عمل جديد."""
    # 1. إرسال اسم فارغ
    resp_empty = await auth_client.post(
        "/workflows", data={"name": "", "trigger_type": "contact.created"}
    )
    assert resp_empty.status_code == 400
    assert "اسم مسار العمل مطلوب" in resp_empty.text

    # 2. إرسال مشغل غير صالح
    resp_invalid_trigger = await auth_client.post(
        "/workflows", data={"name": "مسار تجريبي", "trigger_type": "invalid_trigger"}
    )
    assert resp_invalid_trigger.status_code == 400
    assert "نوع المشغل غير صالح" in resp_invalid_trigger.text

    # 3. إرسال مسار صالح بنجاح
    valid_graph = (
        '{"nodes": [{"id": "node_1", "type": "action", "config": {"action": "update_stage"}}]}'
    )
    resp_success = await auth_client.post(
        "/workflows",
        data={
            "name": "مسار تجريبي ناجح",
            "description": "شرح تجريبي",
            "trigger_type": "contact.created",
            "workflow_graph": valid_graph,
        },
    )
    # UX: إنشاء المسار يفتح لوحة الرسم مباشرة (No Dead Ends)
    assert resp_success.status_code in (204, 303)
    if resp_success.status_code == 303:
        assert resp_success.headers.get("location", "").endswith("/builder")
    else:
        assert "workflowSaved" in resp_success.headers.get("HX-Trigger", "")


@pytest.mark.asyncio
async def test_toggle_workflow_active(auth_client: AsyncClient, db_session: AsyncSession):
    """التحقق من تبديل حالة تفعيل المسار بزر تفاعلي مباشر."""
    wf = await workflow_repository.create_workflow(
        db_session,
        WorkflowCreate(
            name="مسار التبديل",
            trigger_type=WorkflowTriggerType.MANUAL,
            is_active=True,
        ),
    )

    # تبديل إلى معطل
    patch_resp = await auth_client.patch(f"/workflows/{wf.id}/toggle")
    assert patch_resp.status_code == 200
    assert "معطل مؤقتاً" in patch_resp.text

    # إعادة التبديل إلى نشط
    patch_resp_2 = await auth_client.patch(f"/workflows/{wf.id}/toggle")
    assert patch_resp_2.status_code == 200
    assert "نشط ومفعل" in patch_resp_2.text


@pytest.mark.asyncio
async def test_delete_and_restore_workflow_api(auth_client: AsyncClient, db_session: AsyncSession):
    """التحقق من حذف مسار العمل ناعماً واسترجاعه عبر الـ API."""
    wf = await workflow_repository.create_workflow(
        db_session,
        WorkflowCreate(
            name="مسار الحذف والاسترجاع",
            trigger_type=WorkflowTriggerType.MANUAL,
        ),
    )

    # حذف ناعم
    del_resp = await auth_client.delete(f"/workflows/{wf.id}")
    assert del_resp.status_code == 204
    assert del_resp.headers.get("HX-Trigger") == "workflowDeleted"

    # التحقق من ظهوره في سلة المحذوفات واختفائه من النشطة
    trash_resp = await auth_client.get(
        "/workflows?view_deleted=true", headers={"HX-Request": "true"}
    )
    assert trash_resp.status_code == 200
    assert "مسار الحذف والاسترجاع" in trash_resp.text

    active_resp = await auth_client.get(
        "/workflows?view_deleted=false", headers={"HX-Request": "true"}
    )
    assert active_resp.status_code == 200
    assert "مسار الحذف والاسترجاع" not in active_resp.text

    # استرجاع
    restore_resp = await auth_client.post(f"/workflows/{wf.id}/restore")
    assert restore_resp.status_code == 204
    assert restore_resp.headers.get("HX-Trigger") == "workflowRestored"

    # التأكد من عودته للنشطة واختفائه من السلة
    active_again = await auth_client.get(
        "/workflows?view_deleted=false", headers={"HX-Request": "true"}
    )
    assert active_again.status_code == 200
    assert "مسار الحذف والاسترجاع" in active_again.text


@pytest.mark.asyncio
async def test_trigger_test_run_modal(auth_client: AsyncClient, db_session: AsyncSession):
    """التحقق من إطلاق جلسة تشغيل تجريبية واسترجاع النافذة المنبثقة بالخطوات."""
    graph = {
        "nodes": [
            {
                "id": "node_1",
                "type": "trigger",
                "next": "node_2",
            },
            {
                "id": "node_2",
                "type": "action",
                "config": {"action": "send_whatsapp", "template": "hello"},
                "next": None,
            },
        ]
    }

    wf = await workflow_repository.create_workflow(
        db_session,
        WorkflowCreate(
            name="مسار الاختبار اللحظي",
            trigger_type=WorkflowTriggerType.WEBHOOK_RECEIVED,
            workflow_graph=graph,
            is_active=True,
        ),
    )

    resp = await auth_client.post(f"/workflows/{wf.id}/test-run")
    assert resp.status_code == 200
    assert "text/html" in resp.headers["content-type"]
    text = resp.text
    assert "جلسة تشغيل #" in text
    assert "اكتملت بنجاح" in text
    assert "send_whatsapp" in text


@pytest.mark.asyncio
async def test_get_workflow_builder_canvas(auth_client: AsyncClient, db_session: AsyncSession):
    """التحقق من تحميل صفحة لوحة الرسم التفاعلية (DAG Canvas) بكافة مكوناتها."""
    wf = await workflow_repository.create_workflow(
        db_session,
        WorkflowCreate(
            name="مسار الكانفاس المرئي",
            trigger_type=WorkflowTriggerType.CONTACT_CREATED,
            workflow_graph={"nodes": [{"id": "node_1", "type": "trigger"}]},
        ),
    )

    resp = await auth_client.get(f"/workflows/{wf.id}/builder")
    assert resp.status_code == 200
    assert "text/html" in resp.headers["content-type"]
    text = resp.text
    assert "drawflow" in text
    assert "workflow-builder-data" in text
    assert "node-inspector-drawer" in text
    assert "btn-save-canvas" in text
    assert "workflow_builder.js" in text
    assert wf.name in text


@pytest.mark.asyncio
async def test_update_workflow_graph_api(auth_client: AsyncClient, db_session: AsyncSession):
    """التحقق من حفظ المخطط الشبكي للعقد والروابط من الكانفاس إلى قاعدة البيانات بنجاح."""
    wf = await workflow_repository.create_workflow(
        db_session,
        WorkflowCreate(
            name="مسار حفظ المخطط",
            trigger_type=WorkflowTriggerType.MANUAL,
            workflow_graph={},
        ),
    )

    new_graph = {
        "nodes": [
            {"id": "node_1", "type": "trigger", "next": "node_2"},
            {
                "id": "node_2",
                "type": "action",
                "config": {"action": "update_contact_stage", "stage": "won"},
                "next": None,
            },
        ]
    }

    resp = await auth_client.put(
        f"/workflows/{wf.id}/graph",
        json={"workflow_graph": new_graph},
    )
    assert resp.status_code == 200
    json_data = resp.json()
    assert json_data["status"] == "success"
    assert json_data["nodes_count"] == 2

    # التحقق من حفظها فعلياً في قاعدة البيانات
    refreshed_wf = await workflow_repository.get_by_id(db_session, wf.id)
    assert refreshed_wf is not None
    assert len(refreshed_wf.workflow_graph["nodes"]) == 2
    assert refreshed_wf.workflow_graph["nodes"][1]["config"]["stage"] == "won"


@pytest.mark.asyncio
async def test_update_workflow_graph_api_validation_failure(
    auth_client: AsyncClient, db_session: AsyncSession
):
    """التحقق من رفض المخططات العبثية وإرجاع 422 مع تفاصيل الأخطاء المنطقية."""
    wf = await workflow_repository.create_workflow(
        db_session,
        WorkflowCreate(
            name="مسار فحص الرفض",
            trigger_type=WorkflowTriggerType.MANUAL,
            workflow_graph={},
        ),
    )

    # مخطط يحتوي على ربط طرفي الشرط بنفس العقدة
    invalid_graph = {
        "nodes": [
            {"id": "node_1", "type": "trigger", "next": "node_cond"},
            {
                "id": "node_cond",
                "type": "condition",
                "on_true": "node_act",
                "on_false": "node_act",  # خطأ!
            },
            {"id": "node_act", "type": "action", "next": None},
        ]
    }

    resp = await auth_client.put(
        f"/workflows/{wf.id}/graph",
        json={"workflow_graph": invalid_graph},
    )
    assert resp.status_code == 422
    err_detail = resp.json()["detail"]
    assert "DAG Validation Failed" in err_detail["message"]
    assert len(err_detail["errors"]) > 0
    assert any("لا يمكن ربط فرع الإيجاب" in err for err in err_detail["errors"])
