"""
Pydantic v2 schemas for the semantic and hybrid search module.
"""

import enum
from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class SearchTargetType(str, enum.Enum):
    """Entity types supported by semantic and hybrid search."""

    ALL = "all"
    CONTACTS = "contacts"
    TICKETS = "tickets"
    INTERACTIONS = "interactions"
    DEALS = "deals"


class SearchResultItem(BaseModel):
    """Individual search result item returned to the caller."""

    model_config = ConfigDict(from_attributes=True)

    id: int = Field(..., description="المعرف الفريد للسجل")
    target_type: str = Field(..., description="نوع السجل (ticket أو interaction)")
    type_label: str = Field(..., description="المسمى بالعربية (تذكرة دعم فني أو محادثة)")
    title: str = Field(..., description="عنوان التذكرة أو ملخص المحادثة")
    snippet: str = Field(..., description="مقتطف من تفاصيل المشكلة أو نص المحادثة")
    similarity_score: float = Field(..., description="نسبة التطابق الدلالي من 0.0 إلى 1.0")
    similarity_percent: int = Field(..., description="نسبة التطابق المئوية (مثلاً 92%)")
    badge_variant: str = Field(
        default="primary", description="لون الشارة (primary, warning, info, success)"
    )
    url: str = Field(..., description="الرابط المباشر للوصول للتذكرة أو صفحة العميل")
    created_at: datetime | None = Field(default=None, description="تاريخ إنشاء السجل")
    contact_name: str | None = Field(default=None, description="اسم العميل المرتبط إن وجد")
    match_reason: str | None = Field(default=None, description="سبب ظهور النتيجة وتطابقها")
    metadata: dict[str, Any] = Field(
        default_factory=dict, description="بيانات إضافية مثل الحالة أو الأولوية"
    )


class SearchResponse(BaseModel):
    """Complete search API response payload."""

    model_config = ConfigDict(from_attributes=True)

    query: str = Field(..., description="نص البحث المدخل")
    target_type: SearchTargetType = Field(default=SearchTargetType.ALL)
    total_results: int = Field(..., description="إجمالي النتائج المطابقة")
    execution_time_ms: float = Field(..., description="زمن التنفيذ بالميلي ثانية")
    items: list[SearchResultItem] = Field(default_factory=list, description="قائمة النتائج المرتبة")
