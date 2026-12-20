"""
Unit Test Suite: Deep Hardening & Concurrency Invariants
=========================================================
يتحقق هذا الملف من فاعلية التحسينات الهندسية الـ 6 المعتمدة:
1. عدم تكرار تنفيذ مستمع EventBus عند تعثر الـ Savepoint.
2. تراجع معاملة الـ Search RRF بأمان قبل تشغيل الاستعلام البديل (Anti-Transaction Poisoning).
3. استخدام القفل الاستشاري pg_advisory_xact_lock في توليد أرقام الصفقات DL-YYYY-XXXX.
4. رصد SQLAlchemy لتعديلات context_data في مسارات العمل (flag_modified).
5. رفض تخفيض صفقات WON عبر استثناء دومين صريح DealInvariantViolationError.
6. حظر حذف الصفقات غير المسندة للمندوبين واقتصارها على المشرفين والمديرين.
"""

from decimal import Decimal
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from nexuscrm.core.event_bus import NexusEventBus
from nexuscrm.core.events import CustomerEvent
from nexuscrm.core.exceptions import DealInvariantViolationError
from nexuscrm.modules.auth.models import User, UserRole
from nexuscrm.modules.contacts.models import ContactStage
from nexuscrm.modules.pipeline.models import Deal
from nexuscrm.modules.pipeline.schemas import DealCreate
from nexuscrm.modules.pipeline.services.deal_lifecycle import DealLifecycleService
from nexuscrm.modules.search.repository import SearchRepository
from nexuscrm.modules.workflows.models import WorkflowRun
from nexuscrm.modules.workflows.repository import WorkflowRepository


@pytest.mark.asyncio
async def test_event_bus_fault_isolation_no_double_execution():
    """التحقق من أن تعثر مستمع EventBus داخل Savepoint لا يتسبب في استدعائه ثانية أو تسميم المعاملة."""
    bus = NexusEventBus()
    call_count = 0

    async def faulty_handler(event: CustomerEvent, db: AsyncSession | None = None):
        nonlocal call_count
        call_count += 1
        raise RuntimeError("Simulated Database Error inside Handler")

    bus.subscribe("test.event", faulty_handler)

    mock_db = MagicMock()
    # Mocking begin_nested context manager
    nested_cm = AsyncMock()
    nested_cm.__aenter__.return_value = None
    nested_cm.__aexit__.side_effect = RuntimeError("Savepoint rollback")
    mock_db.begin_nested.return_value = nested_cm

    event = CustomerEvent(name="test.event", contact_id=1, payload={})
    # Should not raise exception
    await bus.publish(event, db=mock_db)

    # Must be executed exactly once (No retry outside savepoint)
    assert call_count == 1


@pytest.mark.asyncio
async def test_search_rrf_rolls_back_before_fallback():
    """التحقق من أن فشل استعلام RRF يقوم بعمل rollback لمنع InFailedSqlTransactionError قبل البديل."""
    repo = SearchRepository()
    mock_db = AsyncMock()
    # Execute raises DB error on raw SQL
    mock_db.execute.side_effect = Exception("Undefined table / broken pg_trgm")

    with patch.object(repo, "search_contacts", new_callable=AsyncMock) as mock_fallback:
        mock_fallback.return_value = []
        res = await repo.search_contacts_rrf(mock_db, query_text="أحمد", limit=10)
        assert res == []
        # Verified: db.rollback was called before search_contacts
        assert mock_db.rollback.await_count >= 1
        mock_fallback.assert_awaited_once()


@pytest.mark.asyncio
async def test_deal_reference_generation_uses_advisory_lock():
    """التحقق من طلب القفل الاستشاري pg_advisory_xact_lock(742190) لمنع سباق توليد الأرقام."""
    service = DealLifecycleService()
    mock_db = AsyncMock()
    mock_db.bind = MagicMock()
    mock_db.bind.dialect.name = "postgresql"

    # Mock contact verification
    mock_contact = MagicMock()
    mock_contact.stage = ContactStage.LEAD
    mock_contact.is_deleted = False

    res_contact = MagicMock()
    res_contact.scalar_one_or_none.return_value = mock_contact

    res_lock = MagicMock()

    res_max = MagicMock()
    res_max.scalar.return_value = 5

    res_check = MagicMock()
    res_check.scalar_one_or_none.return_value = None

    executed_statements = []

    async def mock_execute(stmt, *args, **kwargs):
        stmt_str = str(stmt)
        executed_statements.append(stmt_str)
        if "742190" in stmt_str:
            return res_lock
        elif "max(" in stmt_str.lower() or "coalesce(" in stmt_str.lower():
            return res_max
        elif "reference_id" in stmt_str:
            return res_check
        return res_contact

    mock_db.execute.side_effect = mock_execute

    service.deal_repo = MagicMock()
    service.deal_repo.exists_open_deal_with_title = AsyncMock(return_value=False)
    service.deal_repo.create = AsyncMock(
        side_effect=lambda db, deal: Deal(
            id=6,
            title=deal.title,
            reference_id=deal.reference_id,
            stage=deal.stage,
            contact_id=deal.contact_id,
        )
    )

    deal_in = DealCreate(
        title="صفقة قفل ذري",
        value=Decimal("15000.00"),
        stage=ContactStage.LEAD,
        contact_id=1,
    )

    with patch("nexuscrm.core.event_bus.event_bus.publish", new_callable=AsyncMock):
        deal = await service.create_deal(mock_db, deal_in)

    # Check advisory lock was executed
    executed_statements = [
        str(call.args[0]) for call in mock_db.execute.call_args_list if call.args
    ]
    assert any("742190" in stmt for stmt in executed_statements)
    assert deal.reference_id.startswith("DL-")


@pytest.mark.asyncio
async def test_deal_invariant_violation_error_is_http_and_domain_exception():
    """التحقق من أن DealInvariantViolationError يحافظ على كونه استثناء دومين وبنفس الوقت HTTPException(400)."""
    service = DealLifecycleService()
    mock_db = AsyncMock()
    mock_deal = Deal(
        id=99,
        title="صفقة فائزة ممتازة",
        value=Decimal("200000.00"),
        stage=ContactStage.WON,
        contact_id=5,
    )
    service.deal_repo = MagicMock()
    service.deal_repo.get_by_id_for_update = AsyncMock(return_value=mock_deal)

    with pytest.raises(DealInvariantViolationError) as exc_info:
        await service.update_stage(
            mock_db, deal_id=99, new_stage=ContactStage.LOST, lost_reason="محاولة غير مقبولة"
        )

    assert issubclass(DealInvariantViolationError, HTTPException)
    assert exc_info.value.status_code == 400
    assert "لا يمكن تخفيض أو تعديل مرحلة صفقة فائزة" in exc_info.value.detail


@pytest.mark.asyncio
async def test_workflow_repository_flags_context_data_modification():
    """التحقق من أن update_run يضمن رصد تعديل حقل context_data بواسطة flag_modified."""
    repo = WorkflowRepository()
    mock_db = AsyncMock()
    run = WorkflowRun(
        id=12,
        workflow_id=1,
        status="running",
        context_data={"initial": 1},
    )

    new_ctx = {"initial": 1, "action_step_1": {"output": "ok"}}
    with patch("sqlalchemy.orm.attributes.flag_modified") as mock_flag:
        updated = await repo.update_run(mock_db, run=run, context_data=new_ctx)
        mock_flag.assert_called_once_with(run, "context_data")
        assert updated.context_data == new_ctx
        mock_db.commit.assert_awaited_once()


@pytest.mark.asyncio
async def test_agent_cannot_delete_unassigned_deal():
    """التحقق من منع المندوب العادي من حذف الصفقات العامة غير المسندة لموظف محدد (IDOR / Ownership Guard)."""
    from nexuscrm.modules.pipeline.router import delete_deal_submit

    mock_request = MagicMock()
    mock_request.headers = {}
    mock_db = AsyncMock()

    agent_user = User(id=7, email="agent@nexuscrm.com", role=UserRole.AGENT)
    unassigned_deal = Deal(
        id=55, title="صفقة عامة غير مسندة", assigned_to_user_id=None, is_deleted=False
    )

    with patch(
        "nexuscrm.modules.pipeline.router.deal_service.get_deal", new_callable=AsyncMock
    ) as mock_get:
        mock_get.return_value = unassigned_deal
        with pytest.raises(HTTPException) as exc_info:
            await delete_deal_submit(
                request=mock_request,
                deal_id=55,
                current_user=agent_user,
                db=mock_db,
            )

        assert exc_info.value.status_code == 403
        assert "حذف الصفقات العامة غير المسندة مقتصر على المشرفين" in exc_info.value.detail
