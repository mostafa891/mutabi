"""
اختبارات الوحدة للناقل الحدثي وعقود أحداث الدومين (Unit Tests for MutabiEventBus & CustomerEvent).
يتحقق من سلامة العقود، عزل الأعطال، والاستماع المتعدد والشامل (*).
"""

from datetime import datetime

import pytest

from mutabi.core.event_bus import MutabiEventBus
from mutabi.core.events import CustomerEvent, EventTypes


def test_customer_event_creation_and_immutability():
    """التحقق من إنشاء كائن الحدث والالتزام بنموذج Pydantic v2 وعدم القابلية للتعديل بعد الإنشاء."""
    event = CustomerEvent(
        name=EventTypes.DEAL_WON,
        contact_id=42,
        actor_user_id=1,
        payload={"deal_id": 100, "value": 50000.0, "currency": "SAR"},
    )

    assert event.name == "deal.won"
    assert event.contact_id == 42
    assert event.actor_user_id == 1
    assert event.payload["value"] == 50000.0
    assert isinstance(event.event_id, str)
    assert len(event.event_id) > 10
    assert isinstance(event.timestamp, datetime)

    from pydantic import ValidationError

    # التحقق من أن الكائن مجمد (Immutable / frozen) لمنع التلاعب بالحدث أثناء مروره بين المستمعين
    with pytest.raises(ValidationError):
        event.contact_id = 99  # type: ignore[misc]


@pytest.mark.asyncio
async def test_event_bus_subscribe_and_publish():
    """التحقق من تسجيل مستمع ونشر الحدث بنجاح."""
    bus = MutabiEventBus()
    received_events: list[CustomerEvent] = []

    @bus.on(EventTypes.DEAL_STAGE_CHANGED)
    async def on_deal_moved(event: CustomerEvent):
        received_events.append(event)

    test_event = CustomerEvent(
        name=EventTypes.DEAL_STAGE_CHANGED,
        contact_id=10,
        payload={"old_stage": "lead", "new_stage": "qualified"},
    )

    await bus.publish(test_event)

    assert len(received_events) == 1
    assert received_events[0].event_id == test_event.event_id
    assert received_events[0].payload["new_stage"] == "qualified"


@pytest.mark.asyncio
async def test_event_bus_wildcard_listener():
    """التحقق من أن مستمع النطاق العام (*) يتلقى جميع الأحداث مهما كان نوعها."""
    bus = MutabiEventBus()
    all_events: list[str] = []

    @bus.on("*")
    async def global_audit_listener(event: CustomerEvent):
        all_events.append(event.name)

    await bus.publish(CustomerEvent(name=EventTypes.DEAL_WON, contact_id=1))
    await bus.publish(CustomerEvent(name=EventTypes.TICKET_CREATED, contact_id=2))
    await bus.publish(CustomerEvent(name=EventTypes.INTERACTION_LOGGED, contact_id=3))

    assert len(all_events) == 3
    assert all_events == ["deal.won", "ticket.created", "interaction.logged"]


@pytest.mark.asyncio
async def test_event_bus_fault_isolation():
    """
    التحقق الصارم من مبدأ عزل الأعطال (Fault Isolation):
    إذا تعطل أحد المستمعين ورمى استثناءً كارثياً، يجب ألا يتعطل باقي المستمعين وألا يفشل أمر publish.
    """
    bus = MutabiEventBus()
    successful_calls: list[str] = []

    @bus.on(EventTypes.DEAL_WON)
    async def failing_listener(event: CustomerEvent):
        raise RuntimeError("انقطاع وهمي في خادم خارجي!")

    @bus.on(EventTypes.DEAL_WON)
    async def healthy_listener(event: CustomerEvent):
        successful_calls.append("healthy_done")

    event = CustomerEvent(name=EventTypes.DEAL_WON, contact_id=5)

    # يجب ألا يرمي publish أي استثناء بالرغم من تعطل failing_listener
    await bus.publish(event)

    assert len(successful_calls) == 1
    assert successful_calls[0] == "healthy_done"


@pytest.mark.asyncio
async def test_event_bus_clear():
    """التحقق من تفريغ سجل المستمعين بنجاح."""
    bus = MutabiEventBus()

    @bus.on(EventTypes.TICKET_RESOLVED)
    async def dummy(event: CustomerEvent):
        pass

    assert len(bus._handlers[EventTypes.TICKET_RESOLVED]) == 1
    bus.clear()
    assert len(bus._handlers) == 0
