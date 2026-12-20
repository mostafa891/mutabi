"""
اختبارات التحقق الصارمة لإصلاحات المرحلة 1 (P0 Hotfixes Verification).
يغطي هذا الملف:
1. اختبارات الوقاية من هجمات SSRF في Webhooks الصادرة.
2. اختبارات عزل وضع المحاكاة والاختبار التجريبي للـ Workflows (Dry-Run Isolation).
3. اختبارات منع حقن الصفقات الوهمية على طلبات الـ GET للكانبان.
"""

from decimal import Decimal
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from nexuscrm.core.security import is_safe_webhook_url
from nexuscrm.modules.contacts.models import ContactStage
from nexuscrm.modules.pipeline.service import DealService
from nexuscrm.modules.workflows.actions_executor import WorkflowExternalActions
from nexuscrm.modules.workflows.engine import WorkflowExecutionEngine
from nexuscrm.modules.workflows.models import WorkflowRun, WorkflowRunStatus


def test_ssrf_validation_blocks_private_and_loopback_ips():
    """التحقق من حظر كافة نطاقات العناوين المحلية والخاصة والـ Loopback."""
    # عناوين الـ Loopback
    is_safe, reason = is_safe_webhook_url("http://127.0.0.1:8001/internal")
    assert not is_safe
    assert "محظور أمنياً" in reason

    is_safe, _ = is_safe_webhook_url("http://localhost:8000/api")
    assert not is_safe

    # عناوين الـ Cloud Metadata
    is_safe, _ = is_safe_webhook_url("http://169.254.169.254/latest/meta-data/")
    assert not is_safe

    # العناوين الخاصة بمختلف الفئات (Class A, B, C)
    is_safe, _ = is_safe_webhook_url("http://10.0.0.1/admin")
    assert not is_safe

    is_safe, _ = is_safe_webhook_url("http://172.16.0.5:6379")
    assert not is_safe

    is_safe, _ = is_safe_webhook_url("http://192.168.1.100/status")
    assert not is_safe

    # البروتوكولات غير المسموحة
    is_safe, reason = is_safe_webhook_url("ftp://example.com/file")
    assert not is_safe
    assert "بروتوكول غير مسموح" in reason

    is_safe, _ = is_safe_webhook_url("file:///etc/passwd")
    assert not is_safe


@pytest.mark.asyncio
async def test_outbound_webhook_rejects_ssrf_destination():
    """التحقق من أن عقدة الـ Webhook ترفض العناوين غير الآمنة فوراً وترجع blocked_by_security."""
    res = await WorkflowExternalActions.execute_outbound_webhook(
        node_data={"url": "http://127.0.0.1:8001/ai/extract", "method": "POST"},
        context={"test_mode": False},
        interpolate_fn=lambda t, c: t,
    )
    assert res["status"] == "blocked_by_security"
    assert "محظور أمنياً" in res["error"]


@pytest.mark.asyncio
async def test_workflow_external_actions_dry_run_isolation():
    """التحقق من أن وضع المحاكاة (test_mode) يعزل الإرسال الخارجي للبريد والواتساب."""
    # فحص محاكاة البريد الإلكتروني
    with patch(
        "nexuscrm.core.mailer.mailer_service.send_email", new_callable=AsyncMock
    ) as mock_send_email:
        email_res = await WorkflowExternalActions.execute_send_email(
            node_data={"to": "customer@example.com", "subject": "اختبار", "body": "مرحبا"},
            context={"test_mode": True},
            interpolate_fn=lambda t, c: t,
        )
        assert email_res["status"] == "simulated"
        assert email_res["mode"] == "dry_run"
        assert email_res["sent"] is True
        # التأكد التام من عدم استدعاء دالة الإرسال الفعلية
        mock_send_email.assert_not_called()

    # فحص محاكاة رسائل WhatsApp
    whatsapp_res = await WorkflowExternalActions.execute_send_whatsapp(
        node_data={"phone": "+966500000000", "message": "رسالة تجريبية"},
        context={"test_mode": True},
        interpolate_fn=lambda t, c: t,
    )
    assert whatsapp_res["status"] == "simulated"
    assert whatsapp_res["mode"] == "dry_run"


@pytest.mark.asyncio
async def test_workflow_engine_action_node_dry_run_no_db_mutation():
    """التحقق من أن وضع المحاكاة في المحرك لا يُعدل قاعدة البيانات ولا يقوم بـ commit."""
    mock_db = AsyncMock(spec=AsyncSession)
    mock_db.commit = AsyncMock()
    mock_result = MagicMock()
    mock_result.scalar_one_or_none.return_value = 101
    mock_db.execute.return_value = mock_result

    run = WorkflowRun(
        id=123,
        workflow_id=1,
        contact_id=101,
        status=WorkflowRunStatus.RUNNING,
        context_data={"test_mode": True},
    )

    engine = WorkflowExecutionEngine()

    # 1. تجربة تغيير مرحلة العميل
    res_stage = await engine._execute_action(
        db=mock_db,
        config={"action": "update_contact_stage", "stage": "qualified"},
        run=run,
    )
    assert res_stage["status"] == "success"
    assert res_stage["simulated"] is True
    assert res_stage["mode"] == "dry_run"
    mock_db.commit.assert_not_called()

    # 2. تجربة إنشاء تذكرة
    res_ticket = await engine._execute_action(
        db=mock_db,
        config={"action": "create_ticket", "subject": "تذكرة تجريبية"},
        run=run,
    )
    assert res_ticket["status"] == "created"
    assert res_ticket["simulated"] is True
    assert res_ticket["mode"] == "dry_run"
    mock_db.commit.assert_not_called()

    # 3. تجربة إنشاء صفقة
    res_deal = await engine._execute_action(
        db=mock_db,
        config={"action": "create_deal", "title": "صفقة تجريبية", "value": "25000"},
        run=run,
    )
    assert res_deal["status"] == "created"
    assert res_deal["simulated"] is True
    assert res_deal["mode"] == "dry_run"
    mock_db.commit.assert_not_called()


@pytest.mark.asyncio
async def test_kanban_board_data_does_not_mutate_db_when_empty():
    """التحقق من أن دالة get_kanban_board_data لا تحقن صفقات وهمية عندما تكون اللوحة فارغة."""
    mock_db = AsyncMock(spec=AsyncSession)
    mock_deal_repo = AsyncMock()
    mock_contact_repo = AsyncMock()

    # محاكاة لوحة صفقات فارغة تماماً
    mock_deal_repo.get_deals_grouped_by_stage.return_value = {s: [] for s in ContactStage}
    mock_deal_repo.get_pipeline_stats.return_value = dict.fromkeys(ContactStage, 0)
    mock_deal_repo.get_pipeline_financial_summary.return_value = {
        "total_count": 0,
        "total_value": Decimal("0.00"),
        "weighted_value": Decimal("0.00"),
    }

    service = DealService(deal_repo=mock_deal_repo, contact_repo=mock_contact_repo)

    result = await service.get_kanban_board_data(mock_db, search="nonexistent_deal")

    assert result["total_active"] == 0
    assert result["total_value"] == Decimal("0.00")
    # التأكد التام من عدم استدعاء contact_repo.list_all لحقن صفقات وهمية
    mock_contact_repo.list_all.assert_not_called()
    # التأكد التام من عدم استدعاء commit لتعديل قاعدة البيانات على طلب القراءة
    mock_db.commit.assert_not_called()
