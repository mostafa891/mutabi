import uuid
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from nexuscrm.core.security import render_copilot_markdown
from nexuscrm.modules.ai.copilot_service import CopilotService
from nexuscrm.modules.ai.schemas import ExtractedCRMDataSchema
from nexuscrm.modules.workflows.engine import get_nested_value, workflow_engine
from nexuscrm.modules.workflows.models import WorkflowRunStatus
from nexuscrm.modules.workflows.repository import workflow_repository


@pytest.mark.asyncio
async def test_update_run_unset_preserves_and_none_clears_fields():
    db = AsyncMock()
    run = SimpleNamespace(
        status=WorkflowRunStatus.RUNNING,
        current_node_id="node-5",
        error_message="temporary failure",
        started_at=None,
        completed_at=None,
    )

    # Omitting optional args (_UNSET) must preserve existing values
    await workflow_repository.update_run(db, run, status=WorkflowRunStatus.WAITING)
    assert run.status == WorkflowRunStatus.WAITING
    assert run.current_node_id == "node-5"
    assert run.error_message == "temporary failure"

    # Explicit None must clear current_node_id and error_message
    await workflow_repository.update_run(
        db,
        run,
        status=WorkflowRunStatus.COMPLETED,
        current_node_id=None,
        error_message=None,
    )
    assert run.status == WorkflowRunStatus.COMPLETED
    assert run.current_node_id is None
    assert run.error_message is None


def test_get_nested_value_hydrates_deal_ticket_and_agent_flat_payloads():
    payload = {
        "deal_id": 207,
        "deal_value": 48000,
        "ticket_id": 1042,
        "priority": "urgent",
        "agent_name": "سارة العتيبي",
    }

    assert get_nested_value(payload, "deal.id") == 207
    assert get_nested_value(payload, "deal.value") == 48000
    assert get_nested_value(payload, "ticket.id") == 1042
    assert get_nested_value(payload, "ticket.priority") == "urgent"
    assert get_nested_value(payload, "agent.name") == "سارة العتيبي"


@pytest.mark.asyncio
async def test_execute_run_cancels_soft_deleted_workflow():
    db = AsyncMock()
    run_id = uuid.uuid4()
    run = SimpleNamespace(
        id=run_id,
        workflow_id=1,
        status=WorkflowRunStatus.RUNNING,
        current_node_id=None,
        error_message=None,
        contact_id=None,
        contact=None,
        context_data={},
        workflow=SimpleNamespace(
            id=1, name="deleted_wf", is_deleted=True, is_active=True, workflow_graph={}
        ),
    )

    with (
        patch.object(workflow_repository, "get_run_by_id", AsyncMock(return_value=run)),
        patch.object(workflow_repository, "update_run", AsyncMock()) as mock_update,
    ):
        await workflow_engine.execute_run(db, run_id)

    mock_update.assert_awaited()
    call_kwargs = mock_update.await_args.kwargs
    assert call_kwargs["status"] == WorkflowRunStatus.CANCELLED


@pytest.mark.asyncio
async def test_retry_failed_run_delegates_with_allow_retry_true():
    db = AsyncMock()
    run_id = 42
    redis_pool = object()
    fake_run = SimpleNamespace(id=run_id, status=WorkflowRunStatus.FAILED, current_node_id="node_7")

    with (
        patch.object(workflow_repository, "get_run_by_id", AsyncMock(return_value=fake_run)),
        patch.object(workflow_repository, "list_step_logs", AsyncMock(return_value=[])),
        patch.object(
            workflow_engine,
            "resume_delayed_workflow",
            AsyncMock(return_value="resumed"),
        ) as mock_resume,
    ):
        result = await workflow_engine.retry_failed_run(db, run_id, redis_pool=redis_pool)

    assert result == "resumed"
    mock_resume.assert_awaited_once_with(
        db,
        run_id=run_id,
        start_node_id="node_7",
        redis_pool=redis_pool,
        allow_retry=True,
    )


def test_render_copilot_markdown_formats_markdown_and_strips_xss():
    raw = (
        "### ملخص الأداء\n\n"
        "> [!WARNING] تنبيه عاجل\n\n"
        "- **صفقة آفاق** بقيمة `48000`\n"
        "1. مراجعة التذكرة <script>alert(1)</script>\n"
        '<img src="x" onerror="alert(2)">\n'
        '<a href="javascript:alert(3)">رابط خبيث</a>'
    )
    rendered = render_copilot_markdown(raw)

    assert "<strong>صفقة آفاق</strong>" in rendered
    assert "<code>48000</code>" in rendered
    assert "<ul>" in rendered and "<li>" in rendered
    assert "<ol>" in rendered
    assert "<blockquote>" in rendered
    assert "<script" not in rendered.lower()
    assert "onerror=" not in rendered.lower()
    assert "javascript:" not in rendered.lower()
    assert "<a " not in rendered.lower()


def test_copilot_classify_intent_handles_word_boundaries_and_priority():
    assert CopilotService.classify_intent("مرحبا") == "greeting"
    assert CopilotService.classify_intent("high priority tickets") != "greeting"
    assert CopilotService.classify_intent("أهلاً كم عدد التذاكر المفتوحة؟") == "analytical"


def test_extracted_crm_data_schema_coerces_null_fields_cleanly():
    payload = {
        "contact_name": None,
        "deal_value": None,
        "deal_currency": None,
        "suggested_stage": None,
        "customer_sentiment": None,
        "key_objections": None,
        "interaction_summary": None,
    }
    schema = ExtractedCRMDataSchema.model_validate(payload)

    assert isinstance(schema.contact_name, str)
    assert isinstance(schema.deal_value, Decimal | int | float)
    assert schema.deal_value >= 0
    assert isinstance(schema.deal_currency, str) and schema.deal_currency != ""
    assert isinstance(schema.suggested_stage, str) and schema.suggested_stage != ""
    assert isinstance(schema.customer_sentiment, str)
    assert isinstance(schema.key_objections, list)
    assert isinstance(schema.interaction_summary, str)
