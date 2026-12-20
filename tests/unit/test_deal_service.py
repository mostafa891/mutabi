from decimal import Decimal

import pytest

from nexuscrm.core.config import settings
from nexuscrm.core.pipeline_config import STAGE_DEFAULT_PROBABILITIES
from nexuscrm.modules.contacts.models import ContactStage
from nexuscrm.modules.pipeline.schemas import DealCreate, DealUpdate


def test_stage_default_probabilities_mapping():
    """التحقق من صحة احتمالية النجاح لكل مرحلة من مراحل المسار البيعي."""
    assert STAGE_DEFAULT_PROBABILITIES[ContactStage.LEAD] == 15
    assert STAGE_DEFAULT_PROBABILITIES[ContactStage.QUALIFIED] == 40
    assert STAGE_DEFAULT_PROBABILITIES[ContactStage.PROPOSAL] == 65
    assert STAGE_DEFAULT_PROBABILITIES[ContactStage.NEGOTIATION] == 85
    assert STAGE_DEFAULT_PROBABILITIES[ContactStage.WON] == 100
    assert STAGE_DEFAULT_PROBABILITIES[ContactStage.LOST] == 0


def test_deal_create_schema_defaults():
    deal_in = DealCreate(
        title="عقد تطوير برمجيات",
        value=Decimal("50000.00"),
        contact_id=1,
    )
    assert deal_in.currency == settings.DEFAULT_CURRENCY
    assert deal_in.stage == ContactStage.LEAD
    assert deal_in.probability == 50


def test_deal_update_partial_fields():
    update_data = DealUpdate(
        value=Decimal("75000.00"),
        probability=90,
    )
    dumped = update_data.model_dump(exclude_unset=True)
    assert dumped == {"value": Decimal("75000.00"), "probability": 90}
    assert "title" not in dumped
    assert "stage" not in dumped


@pytest.mark.asyncio
async def test_deal_events_published_on_stage_update():
    """التحقق من أن update_stage ينشر أحداث deal.stage_changed و deal.won بنجاح في event_bus."""
    from unittest.mock import AsyncMock, MagicMock, patch

    from nexuscrm.core.event_bus import event_bus
    from nexuscrm.core.events import CustomerEvent, EventTypes
    from nexuscrm.modules.pipeline.models import Deal
    from nexuscrm.modules.pipeline.service import DealService

    service = DealService()
    captured_events: list[CustomerEvent] = []

    async def capture_stage(event: CustomerEvent):
        captured_events.append(event)

    async def capture_won(event: CustomerEvent):
        captured_events.append(event)

    event_bus.subscribe(EventTypes.DEAL_STAGE_CHANGED, capture_stage)
    event_bus.subscribe(EventTypes.DEAL_WON, capture_won)

    mock_db = AsyncMock()
    mock_exec_res = MagicMock()
    mock_exec_res.scalars.return_value.all.return_value = []
    mock_db.execute.return_value = mock_exec_res

    mock_deal = Deal(
        id=77,
        title="صفقة استشارية",
        value=Decimal("45000.00"),
        currency="SAR",
        stage=ContactStage.PROPOSAL,
        probability=65,
        contact_id=12,
        assigned_to_user_id=1,
    )

    service.deal_repo = MagicMock()
    service.deal_repo.get_by_id_for_update = AsyncMock(return_value=mock_deal)
    service.deal_repo.update = AsyncMock(return_value=mock_deal)
    service.get_deal = AsyncMock(return_value=mock_deal)
    service.contact_repo = MagicMock()
    service.contact_repo.get_by_id = AsyncMock(return_value=None)

    try:
        with patch("nexuscrm.workers.queue.get_arq_pool", new_callable=AsyncMock) as mock_arq:
            mock_arq.return_value = AsyncMock()
            await service.update_stage(mock_db, deal_id=77, new_stage=ContactStage.WON)

        assert any(e.name == EventTypes.DEAL_STAGE_CHANGED for e in captured_events)
        assert any(e.name == EventTypes.DEAL_WON for e in captured_events)
        won_event = next(e for e in captured_events if e.name == EventTypes.DEAL_WON)
        assert won_event.contact_id == 12
        assert won_event.payload["value"] == 45000.0
    finally:
        event_bus.unsubscribe(EventTypes.DEAL_STAGE_CHANGED, capture_stage)
        event_bus.unsubscribe(EventTypes.DEAL_WON, capture_won)
