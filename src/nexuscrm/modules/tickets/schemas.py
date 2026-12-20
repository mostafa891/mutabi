from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field

from nexuscrm.modules.tickets.models import TicketPriority, TicketStatus


class TicketCreate(BaseModel):
    """Schema for creating a new support ticket."""

    contact_id: int = Field(..., description="معرف العميل صاحب التذكرة")
    subject: str = Field(
        ...,
        min_length=3,
        max_length=200,
        description="موضوع التذكرة أو ملخص المشكلة",
    )
    description: str | None = Field(
        default=None,
        description="التفاصيل الكاملة للمشكلة أو الطلب",
    )
    priority: TicketPriority = Field(
        default=TicketPriority.MEDIUM,
        description="مستوى أولوية التذكرة لحساب الـ SLA",
    )
    assigned_to_user_id: int | None = Field(
        default=None,
        description="الموظف المسؤول عن معالجة التذكرة",
    )
    deal_id: int | None = Field(
        default=None,
        description="معرف الصفقة المرتبطة بالتذكرة (اختياري)",
    )
    parent_ticket_id: int | None = Field(
        default=None,
        description="معرف التذكرة الأصلية عند إنشاء تذكرة متابعة مرتبطة",
    )


class TicketUpdate(BaseModel):
    """Schema for partial ticket updates."""

    subject: str | None = Field(default=None, max_length=200)
    description: str | None = None
    status: TicketStatus | None = None
    priority: TicketPriority | None = None
    assigned_to_user_id: int | None = None
    deal_id: int | None = None


class TicketFilter(BaseModel):
    """Schema for ticket filtering and search criteria."""

    status: TicketStatus | None = None
    priority: TicketPriority | None = None
    contact_id: int | None = None
    assigned_to_user_id: int | None = None
    current_user_id: int | None = None
    queue: str | None = None
    search: str | None = None
    is_overdue: bool | None = None
    view_deleted: bool = False
    include_deleted: bool = False
    limit: int = Field(default=50, ge=1, le=10000)
    skip: int = Field(default=0, ge=0)


class TicketCommentCreate(BaseModel):
    """Schema for adding a comment or reply to a ticket."""

    content: str = Field(..., min_length=1, description="نص الرد أو الملاحظة")
    is_internal: bool = Field(
        default=False,
        description="هل هي ملاحظة داخلية للموظفين فقط أم رد مرئي للعميل",
    )


class TicketCommentResponse(BaseModel):
    """API response schema for a ticket comment."""

    id: int
    ticket_id: int
    user_id: int | None = None
    user_name: str | None = None
    content: str
    is_internal: bool
    created_at: datetime

    model_config = ConfigDict(from_attributes=True)


class TicketResponse(BaseModel):
    """API response schema for ticket data."""

    id: int
    contact_id: int
    contact_name: str | None = None
    assigned_to_user_id: int | None = None
    assigned_to_name: str | None = None
    deal_id: int | None = None
    parent_ticket_id: int | None = None
    subject: str
    description: str | None = None
    status: TicketStatus
    priority: TicketPriority
    sla_deadline: datetime | None = None
    first_responded_at: datetime | None = None
    resolved_at: datetime | None = None
    is_sla_breached: bool = False
    comments: list[TicketCommentResponse] = Field(default_factory=list)
    created_at: datetime
    updated_at: datetime

    model_config = ConfigDict(from_attributes=True)
