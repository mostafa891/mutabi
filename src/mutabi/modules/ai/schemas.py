"""AI module data contracts and Pydantic schemas."""

from decimal import Decimal
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator


class ExtractedCRMDataSchema(BaseModel):
    """Schema for AI-extracted CRM data from text or audio pending human-in-the-loop (HITL) review."""

    model_config = ConfigDict(from_attributes=True)

    contact_name: str = Field(default="عميل محتمل", description="اسم العميل الكامل المستخرج")
    contact_phone: str | None = Field(default=None, description="رقم الهاتف إن وجد")
    contact_email: str | None = Field(default=None, description="البريد الإلكتروني إن وجد")
    company_name: str | None = Field(default=None, description="اسم المؤسسة أو الشركة")
    job_title: str | None = Field(default=None, description="المسمى الوظيفي")
    deal_title: str | None = Field(default=None, description="عنوان الصفقة المقترحة")
    deal_value: Decimal = Field(default=Decimal("0.00"), description="القيمة المالية المتوقعة")
    deal_currency: str = Field(default="SAR", description="العملة (SAR, USD, EGP, AED)")
    suggested_stage: str = Field(
        default="lead", description="lead, qualified, proposal, negotiation, won, lost"
    )
    customer_sentiment: Literal["positive", "neutral", "hesitant", "angry"] = Field(
        default="neutral", description="نبرة العميل المستخرجة صوتياً أو نصياً"
    )
    key_objections: list[str] = Field(
        default_factory=list, description="المخاوف والاعتراضات السعرية أو الفنية"
    )
    interaction_summary: str = Field(
        default="تفاعل مستخرج بالذكاء الاصطناعي.",
        description="ملخص تنفيذي للمحادثة باللغة العربية",
    )
    raw_text: str | None = Field(default=None, description="النص الكامل للمحادثة أو تفريغ الصوت")
    extraction_source: str = Field(
        default="llm", description="مصدر الاستخراج: llm أو heuristic أو quota_exhausted"
    )
    audio_fallback_warning: str | None = Field(
        default=None, description="رسالة توضيحية عند تعذر تفريغ الصوت آلياً بسبب الكوتا"
    )

    @field_validator("contact_name", mode="before")
    @classmethod
    def _coerce_contact_name(cls, v: Any) -> str:
        s = str(v).strip() if v is not None else ""
        return s or "عميل محتمل"

    @field_validator("deal_value", mode="before")
    @classmethod
    def _coerce_deal_value(cls, v: Any) -> Decimal:
        if v in (None, ""):
            return Decimal("0.00")
        try:
            d = Decimal(str(v).replace(",", "").strip())
            if not d.is_finite() or d < 0:
                return Decimal("0.00")
            return d
        except Exception:
            return Decimal("0.00")

    @field_validator("deal_currency", mode="before")
    @classmethod
    def _coerce_currency(cls, v: Any) -> str:
        s = str(v).strip().upper() if v is not None else ""
        return s if s in ("SAR", "USD", "EGP", "AED", "EUR") else "SAR"

    @field_validator("suggested_stage", mode="before")
    @classmethod
    def _coerce_stage(cls, v: Any) -> str:
        s = str(v).strip().lower() if v is not None else ""
        return s if s in ("lead", "qualified", "proposal", "negotiation", "won", "lost") else "lead"

    @field_validator("customer_sentiment", mode="before")
    @classmethod
    def _coerce_sentiment(cls, v: Any) -> str:
        s = str(v).strip().lower() if v is not None else ""
        return s if s in ("positive", "neutral", "hesitant", "angry") else "neutral"

    @field_validator("key_objections", mode="before")
    @classmethod
    def _coerce_objections(cls, v: Any) -> list[str]:
        if not v:
            return []
        if isinstance(v, list):
            return [str(x).strip() for x in v if str(x).strip()]
        return [str(v).strip()] if str(v).strip() else []

    @field_validator("interaction_summary", mode="before")
    @classmethod
    def _coerce_summary(cls, v: Any) -> str:
        s = str(v).strip() if v is not None else ""
        return s or "تفاعل مستخرج بالذكاء الاصطناعي."


class WorkflowNodeConfigSchema(BaseModel):
    """Configuration schema for an automation node in the logical workflow plan."""

    model_config = ConfigDict(from_attributes=True)

    id: str
    node_type: Literal[
        "trigger",
        "condition",
        "delay",
        "send_email",
        "send_whatsapp",
        "update_stage",
        "create_ticket",
    ]
    config: dict = Field(default_factory=dict)


class WorkflowEdgeConfigSchema(BaseModel):
    """Configuration schema for a directed edge between two automation nodes."""

    model_config = ConfigDict(from_attributes=True)

    from_node: str
    to_node: str
    output_branch: Literal["output_1", "output_2"] = "output_1"


class GeneratedWorkflowPlanSchema(BaseModel):
    """Logical workflow plan schema prior to conversion into Drawflow coordinates."""

    model_config = ConfigDict(from_attributes=True)

    workflow_name: str
    trigger_type: str
    nodes: list[WorkflowNodeConfigSchema]
    edges: list[WorkflowEdgeConfigSchema]


class AIReviewCommitRequest(BaseModel):
    """Request schema for committing AI-extracted data after human review approval."""

    model_config = ConfigDict(from_attributes=True)

    contact_name: str
    contact_phone: str | None = None
    contact_email: str | None = None
    company_name: str | None = None
    job_title: str | None = None
    deal_title: str | None = None
    deal_value: Decimal = Decimal("0.00")
    deal_currency: str = "SAR"
    stage: str = "lead"
    customer_sentiment: str = "neutral"
    key_objections: list[str] = Field(default_factory=list)
    interaction_summary: str
    raw_text: str | None = None
    channel: str = "whatsapp"
