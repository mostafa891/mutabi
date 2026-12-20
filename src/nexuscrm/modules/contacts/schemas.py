import re
from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, EmailStr, Field, field_validator, model_validator

from nexuscrm.modules.contacts.models import ContactSource, ContactStage

ARABIC_DIGITS_MAP = str.maketrans("٠١٢٣٤٥٦٧٨٩", "0123456789")


def normalize_phone_e164(raw_phone: str | None, default_country_code: str = "+20") -> str | None:
    """Normalize Arabic and international phone numbers to E.164 format to prevent duplicates."""
    if not raw_phone:
        return None
    clean = str(raw_phone).translate(ARABIC_DIGITS_MAP).strip()
    clean = re.sub(r"[^\d+]", "", clean)

    if not clean:
        return None

    digits = re.sub(r"\D", "", clean)
    if len(digits) < 7:
        return None

    if clean.startswith("00"):
        clean = "+" + clean[2:]
    elif clean.startswith("01") and len(clean) == 11:  # رقم مصري محلي 010/011/012/015
        clean = "+20" + clean[1:]
    elif clean.startswith("05") and len(clean) == 10:  # رقم خليجي محلي 05...
        clean = "+966" + clean[1:]
    elif not clean.startswith("+"):
        if len(clean) == 9 and clean.startswith("5"):  # 5xxxxxxxx -> +9665xxxxxxxx
            clean = "+966" + clean
        elif len(clean) == 10 and clean.startswith("1"):  # 10xxxxxxxx -> +2010xxxxxxxx
            clean = "+20" + clean
        elif len(clean) >= 7:
            clean = f"{default_country_code}{clean.lstrip('0')}"

    return clean or None


class ContactBase(BaseModel):
    """Base schema for contact fields."""

    name: str = Field(
        ...,
        min_length=1,
        max_length=150,
        description="اسم العميل الكامل أو اسم الشركة",
    )
    phone: str | None = Field(
        default=None,
        max_length=50,
        description="رقم الهاتف للتواصل أو الواتساب",
    )
    email: EmailStr | None = Field(
        default=None,
        description="البريد الإلكتروني للعميل",
    )
    stage: ContactStage = Field(
        default=ContactStage.LEAD,
        description="المرحلة الحالية في مسار المبيعات",
    )
    source: ContactSource = Field(
        default=ContactSource.MANUAL,
        description="مصدر قدوم العميل للنظام",
    )
    notes: str | None = Field(
        default=None,
        description="ملاحظات وتفاصيل إضافية حول العميل",
    )
    company: str | None = Field(
        default=None,
        max_length=150,
        description="اسم الشركة أو المؤسسة",
    )
    job_title: str | None = Field(
        default=None,
        max_length=100,
        description="المسمى الوظيفي للعميل",
    )
    owner_id: int | None = Field(
        default=None,
        description="معرف الموظف المسؤول عن العميل",
    )
    priority: str = Field(
        default="medium",
        description="أولوية العميل: low, medium, high",
    )
    last_contacted_at: datetime | None = Field(
        default=None,
        description="تاريخ ووقت آخر تواصل مع العميل",
    )
    custom_fields: dict[str, Any] = Field(
        default_factory=dict,
        description="حقول مخصصة ديناميكية إضافية للعميل بصيغة JSONB",
    )

    @field_validator("name", mode="before")
    @classmethod
    def validate_name(cls, v: str) -> str:
        if isinstance(v, str):
            v = v.strip()
        if not v:
            raise ValueError("اسم العميل لا يمكن أن يكون فارغاً")
        return v

    @field_validator("phone", mode="before")
    @classmethod
    def validate_phone(cls, v: str | None) -> str | None:
        if v is None:
            return None
        if isinstance(v, str):
            v = v.strip()
            if not v:
                return None
            digits_only = re.sub(r"\D", "", v)
            if len(digits_only) < 7:
                raise ValueError("رقم الهاتف يجب أن يحتوي على 7 أرقام على الأقل")
            norm = normalize_phone_e164(v)
            return norm
        return v


class ContactCreate(ContactBase):
    """Schema for creating a new contact."""

    @model_validator(mode="after")
    def check_at_least_one_contact_method(self) -> "ContactCreate":
        """Ensure at least one contact method (phone or email) is provided."""
        if not self.email and not self.phone:
            raise ValueError("يجب توفير رقم هاتف أو بريد إلكتروني واحد على الأقل للعميل")
        return self


class ContactUpdate(BaseModel):
    """Schema for partial contact updates (all fields optional)."""

    name: str | None = Field(default=None, min_length=1, max_length=150)
    phone: str | None = Field(default=None, max_length=50)
    email: EmailStr | None = Field(default=None)
    stage: ContactStage | None = Field(default=None)
    source: ContactSource | None = Field(default=None)
    notes: str | None = Field(default=None)
    company: str | None = Field(default=None, max_length=150)
    job_title: str | None = Field(default=None, max_length=100)
    owner_id: int | None = Field(default=None)
    priority: str | None = Field(default=None)
    last_contacted_at: datetime | None = Field(default=None)
    custom_fields: dict[str, Any] | None = Field(
        default=None,
        description="تحديث الحقول المخصصة للعميل",
    )

    @field_validator("name")
    @classmethod
    def validate_name_optional(cls, v: str | None) -> str | None:
        if v is not None:
            v = v.strip()
            if not v:
                raise ValueError("اسم العميل لا يمكن أن يكون فارغاً")
        return v

    @field_validator("phone", mode="before")
    @classmethod
    def validate_phone_optional(cls, v: str | None) -> str | None:
        if v is None:
            return None
        if isinstance(v, str):
            v = v.strip()
            if not v:
                return None
            norm = normalize_phone_e164(v)
            if norm:
                digits_only = re.sub(r"\D", "", norm)
                if len(digits_only) < 7:
                    raise ValueError("رقم الهاتف يجب أن يحتوي على 7 أرقام على الأقل")
                return norm
        return v


class ContactStageUpdate(BaseModel):
    """Schema for updating only the contact's pipeline stage (e.g., Kanban moves)."""

    stage: ContactStage = Field(..., description="المرحلة الجديدة للعميل")


class ContactBulkStageUpdate(BaseModel):
    """Schema for bulk-updating pipeline stages across multiple contacts."""

    contact_ids: list[int] = Field(..., min_length=1, description="قائمة معرفات العملاء المحددين")
    stage: ContactStage = Field(..., description="المرحلة الجديدة للعملاء المحددين")


class ContactBulkDelete(BaseModel):
    """Schema for bulk-deleting selected contacts."""

    contact_ids: list[int] = Field(
        ..., min_length=1, description="قائمة معرفات العملاء المحددين للحذف"
    )


class ContactResponse(ContactBase):
    """Response schema including contact ID, soft-delete state, and timestamps."""

    id: int
    is_deleted: bool
    deleted_at: datetime | None = None
    created_at: datetime
    updated_at: datetime

    model_config = ConfigDict(from_attributes=True)


class ContactFilter(BaseModel):
    """Query parameters schema for filtering, sorting, and paginating contacts."""

    query: str | None = Field(
        default=None, description="نص البحث في الاسم أو البريد أو الهاتف أو الشركة"
    )
    stage: ContactStage | None = Field(default=None, description="فلترة حسب مرحلة المبيعات")
    source: ContactSource | None = Field(default=None, description="فلترة حسب المصدر")
    priority: str | None = Field(default=None, description="فلترة حسب الأولوية: low, medium, high")
    health_category: str | None = Field(
        default=None, description="فلترة تصنيف صحة العميل: golden, at_risk, draining, standard"
    )
    owner_id: int | None = Field(default=None, description="فلترة حسب الموظف المسؤول")
    sort_by: str = Field(
        default="created_at", description="حقل الترتيب: created_at, name, deals_value, priority"
    )
    sort_order: str = Field(default="desc", description="اتجاه الترتيب: asc أو desc")
    include_deleted: bool = Field(default=False, description="تضمين السجلات المحذوفة ناعماً")
    only_deleted: bool = Field(default=False, description="عرض سلة المحذوفات فقط")
    skip: int = Field(default=0, ge=0, description="عدد السجلات المراد تجاوزها")
    limit: int = Field(default=50, ge=1, le=100, description="الحد الأقصى لعدد النتائج")


class ContactMergeRequest(BaseModel):
    """Request schema for merging two duplicate contacts and resolving field conflicts."""

    primary_id: int = Field(..., description="معرف العميل الأساسي الذي سيتم الدمج فيه")
    secondary_id: int = Field(..., description="معرف العميل المكرر الثانوي الذي ستُنقل منه السجلات")
    selected_name: str | None = Field(default=None, description="الاسم المختار للعميل بعد الدمج")
    selected_phone: str | None = Field(default=None, description="رقم الهاتف المختار")
    selected_email: str | None = Field(default=None, description="البريد الإلكتروني المختار")
    selected_company: str | None = Field(default=None, description="اسم الشركة المختار")
    selected_job_title: str | None = Field(default=None, description="المسمى الوظيفي المختار")
    append_notes: bool = Field(
        default=True, description="دمج وإلحاق ملاحظات العميل الثانوي بالأساسي"
    )


class ContactMergeResult(BaseModel):
    """Result summary and migrated-record counts for a contact merge operation."""

    primary_id: int
    secondary_id: int
    deals_migrated: int
    tickets_migrated: int
    interactions_migrated: int
    status: str = "success"
    message: str = "تم دمج العميلين بنجاح ونقل كافة السجلات والصفقات."
