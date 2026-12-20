"""
NexusCRM — Domain Events Specification.
Defines standard event types and payload contracts for the event-driven customer lifecycle.
"""

import uuid
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class EventTypes(StrEnum):
    """Standard domain event names emitted across the system."""

    # أحداث الصفقات والمبيعات
    DEAL_CREATED = "deal.created"
    DEAL_STAGE_CHANGED = "deal.stage_changed"
    DEAL_WON = "deal.won"
    DEAL_LOST = "deal.lost"

    # أحداث الدعم الفني وخدمة العملاء
    TICKET_CREATED = "ticket.created"
    TICKET_SLA_WARNING = "ticket.sla_warning"
    TICKET_SLA_BREACHED = "ticket.sla_breached"
    TICKET_RESOLVED = "ticket.resolved"
    TICKET_COMMENT_ADDED = "ticket.comment_added"

    # أحداث التواصل والتفاعل والميدان
    INTERACTION_LOGGED = "interaction.logged"
    VOICE_RECEIVED = "voice.received"
    VOICE_PROCESSED = "voice.processed"

    # أحداث العملاء وصحة العلاقة
    CONTACT_CREATED = "contact.created"
    CONTACT_UPDATED = "contact.updated"
    HEALTH_SCORE_CHANGED = "health_score.changed"


class CustomerEvent(BaseModel):
    """
    Canonical contract for domain events emitted within NexusCRM,
    representing a business-meaningful state change in a customer's lifecycle.
    """

    model_config = ConfigDict(from_attributes=True, frozen=True)

    event_id: str = Field(
        default_factory=lambda: str(uuid.uuid4()),
        description="المعرف الفريد العالمي للحدث (UUIDv4) لضمان عدم التكرار (Idempotency Key)",
    )
    name: str = Field(
        ...,
        description="اسم الحدث القياسي من EventTypes (مثل: deal.won أو ticket.sla_breached)",
    )
    contact_id: int = Field(
        ...,
        description="معرف العميل المرتبط مباشرة بهذا الحدث",
    )
    actor_user_id: int | None = Field(
        default=None,
        description="معرف المستخدم (الموظف/المدير) الذي قام بالإجراء، أو None إذا كان آلياً",
    )
    payload: dict[str, Any] = Field(
        default_factory=dict,
        description="البيانات الحية المرتبطة بالحدث (مثل قيمة الصفقة، المرحلة السابقة والجديدة)",
    )
    timestamp: datetime = Field(
        default_factory=lambda: datetime.now(UTC),
        description="تاريخ ووقت وقوع الحدث بدقة التوقيت العالمي الموحد",
    )
