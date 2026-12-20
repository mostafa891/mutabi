from datetime import datetime
from decimal import Decimal
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator

from nexuscrm.core.config import settings
from nexuscrm.modules.contacts.models import ContactStage
from nexuscrm.modules.contacts.schemas import ContactResponse


class DealBase(BaseModel):
    """Core fields for a sales deal."""

    title: str = Field(..., min_length=2, max_length=200, description="عنوان أو موضوع الصفقة")
    reference_id: str | None = Field(
        default=None, max_length=30, description="الرمز المرجعي التسلسلي الرسمي (مثل DL-2026-0001)"
    )
    value: Decimal = Field(default=Decimal("0.00"), ge=0, description="القيمة المالية للصفقة")
    currency: str = Field(
        default=settings.DEFAULT_CURRENCY,
        min_length=3,
        max_length=3,
        description="رمز العملة الدولي ISO 4217 (مثل USD, SAR, EUR)",
    )
    stage: ContactStage = Field(default=ContactStage.LEAD, description="المرحلة البيعية الحالية")
    probability: int = Field(default=50, ge=0, le=100, description="احتمالية إغلاق الصفقة (0-100%)")
    expected_close_date: datetime | None = Field(default=None, description="تاريخ الإغلاق المتوقع")
    next_action_at: datetime | None = Field(
        default=None, description="موعد المتابعة أو الإجراء القادم المطلوب"
    )
    notes: str | None = Field(default=None, description="ملاحظات حول الصفقة")
    lost_reason: str | None = Field(
        default=None,
        max_length=100,
        description="سبب خسارة الصفقة في حال نقلها إلى مرحلة LOST",
    )
    ai_detected_loss_reason: str | None = Field(
        default=None,
        max_length=200,
        description="سبب الخسارة المستنتج دلالياً بواسطة الذكاء الاصطناعي",
    )
    custom_fields: dict[str, Any] = Field(
        default_factory=dict,
        description="حقول مخصصة ديناميكية للصفقة بصيغة JSONB",
    )

    @field_validator("currency")
    @classmethod
    def normalize_currency(cls, v: str) -> str:
        return v.strip().upper()


class DealCreate(DealBase):
    """Schema for creating a new deal."""

    contact_id: int = Field(..., description="معرف العميل المرتبط بالصفقة")
    assigned_to_user_id: int | None = Field(default=None, description="معرف مسؤول المبيعات")


class DealUpdate(BaseModel):
    """Schema for partially updating deal fields."""

    title: str | None = Field(default=None, min_length=2, max_length=200)
    reference_id: str | None = Field(default=None, max_length=30)
    value: Decimal | None = Field(default=None, ge=0)
    currency: str | None = Field(default=None, min_length=3, max_length=3)
    stage: ContactStage | None = Field(default=None)
    probability: int | None = Field(default=None, ge=0, le=100)
    expected_close_date: datetime | None = Field(default=None)
    next_action_at: datetime | None = Field(default=None)
    notes: str | None = Field(default=None)
    lost_reason: str | None = Field(default=None, max_length=100)
    ai_detected_loss_reason: str | None = Field(default=None, max_length=200)
    contact_id: int | None = Field(default=None)
    assigned_to_user_id: int | None = Field(default=None)
    custom_fields: dict[str, Any] | None = Field(
        default=None,
        description="تحديث الحقول المخصصة للصفقة",
    )


class DealResponse(DealBase):
    """Response schema for serialized deal data."""

    id: int
    contact_id: int
    assigned_to_user_id: int | None
    created_at: datetime
    updated_at: datetime
    is_rotting: bool = False
    contact: ContactResponse | None = None

    model_config = ConfigDict(from_attributes=True)
