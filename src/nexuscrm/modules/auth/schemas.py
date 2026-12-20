from datetime import datetime

from pydantic import BaseModel, ConfigDict, EmailStr, Field

from nexuscrm.modules.auth.models import UserRole


class UserBase(BaseModel):
    email: EmailStr = Field(description="البريد الإلكتروني الفريد للمستخدم")
    full_name: str | None = Field(default=None, max_length=100, description="الاسم الكامل للمستخدم")
    role: UserRole = Field(default=UserRole.AGENT, description="دور وصلاحية المستخدم")
    is_active: bool = Field(default=True, description="حالة تفعيل الحساب")


class UserCreate(UserBase):
    password: str = Field(
        min_length=8, max_length=128, description="كلمة المرور الصريحة (8 أحرف على الأقل)"
    )


class UserLogin(BaseModel):
    email: EmailStr = Field(description="البريد الإلكتروني")
    password: str = Field(description="كلمة المرور")


class UserResponse(UserBase):
    id: int
    created_at: datetime
    updated_at: datetime

    model_config = ConfigDict(from_attributes=True)


class TokenResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    refresh_token: str | None = None
    expires_in: int | None = None


class RefreshTokenRequest(BaseModel):
    refresh_token: str = Field(..., description="رمز التجديد طويل الأجل")


class ProfileUpdate(BaseModel):
    full_name: str | None = Field(default=None, max_length=100, description="الاسم الكامل الجديد")


class PasswordChangeRequest(BaseModel):
    current_password: str = Field(..., description="كلمة المرور الحالية للتأكيد")
    new_password: str = Field(..., min_length=8, max_length=128, description="كلمة المرور الجديدة")
    confirm_password: str = Field(
        ..., min_length=8, max_length=128, description="تأكيد كلمة المرور الجديدة"
    )
