from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field

from nexuscrm.modules.interactions.models import InteractionChannel


class InteractionCreate(BaseModel):
    """Schema for creating a new contact interaction or activity."""

    channel: InteractionChannel = Field(
        default=InteractionChannel.NOTES,
        description="قناة التواصل أو نوع النشاط (whatsapp, phone, email, meeting, notes, telegram)",
    )
    summary: str | None = Field(
        default=None,
        max_length=255,
        description="عنوان أو ملخص سريع للتفاعل",
    )
    raw_text: str = Field(
        ...,
        min_length=1,
        description="تفاصيل التفاعل أو الملاحظة المدخلة",
    )


class InteractionResponse(BaseModel):
    """Schema for returning interaction details."""

    id: int
    contact_id: int
    user_id: int | None = None
    user_name: str | None = None
    channel: InteractionChannel
    summary: str | None = None
    raw_text: str
    created_at: datetime

    model_config = ConfigDict(from_attributes=True)
