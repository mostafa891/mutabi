from datetime import datetime

from pydantic import BaseModel, ConfigDict, EmailStr, Field

from nexuscrm.modules.auth.models import UserRole


class MemberCreate(BaseModel):
    """Payload schema for creating a new staff member."""

    email: EmailStr = Field(description="البريد الإلكتروني المهني للموظف")
    password: str = Field(min_length=8, max_length=128, description="كلمة المرور الأولية")
    full_name: str | None = Field(
        default=None, max_length=100, description="الاسم الثلاثي أو الثنائي"
    )
    role: UserRole = Field(default=UserRole.AGENT, description="الدور الوظيفي والصلاحيات")
    is_active: bool = Field(default=True, description="تفعيل الحساب فور الإنشاء")


class MemberUpdate(BaseModel):
    """Payload schema for updating staff profile and permissions."""

    full_name: str | None = Field(default=None, max_length=100)
    role: UserRole | None = Field(default=None)
    is_active: bool | None = Field(default=None)
    password: str | None = Field(default=None, min_length=8, max_length=128)


class MemberResponse(BaseModel):
    """Response schema for staff member details and workload KPIs."""

    id: int
    email: str
    full_name: str | None = None
    role: UserRole
    is_active: bool
    created_at: datetime
    updated_at: datetime
    deals_count: int = 0
    tickets_count: int = 0
    contacts_count: int = 0

    model_config = ConfigDict(from_attributes=True)
