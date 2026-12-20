import logging
from typing import Annotated

from fastapi import Depends, HTTPException, Request, status
from fastapi.security import OAuth2PasswordBearer
from sqlalchemy.ext.asyncio import AsyncSession

from nexuscrm.core.config import settings
from nexuscrm.core.database import get_db
from nexuscrm.core.security import decode_access_token
from nexuscrm.modules.auth.models import User, UserRole
from nexuscrm.modules.auth.repository import user_repository

logger = logging.getLogger(__name__)

oauth2_scheme = OAuth2PasswordBearer(
    tokenUrl="/auth/token",
    auto_error=False,
)


async def get_current_user_optional(
    request: Request,
    db: Annotated[AsyncSession, Depends(get_db)],
    token_header: Annotated[str | None, Depends(oauth2_scheme)] = None,
) -> User | None:
    """
    Resolve the current authenticated user from the session cookie, bearer header,
    or silent refresh cookie; returns `None` if unauthenticated without raising.
    """
    # 1. البحث عن التوكن في الكوكيز أولاً (النمط الأساسي للمتصفح و HTMX)
    token = request.cookies.get(settings.COOKIE_NAME)

    # 2. إذا لم يوجد في الكوكيز، البحث في Header (للـ APIs)
    if not token and token_header:
        token = token_header

    # 1. فحص رمز الوصول في الكوكيز أو الترويسة
    if token:
        payload = decode_access_token(token)
        if payload:
            user_id_str = payload.get("sub")
            if user_id_str:
                try:
                    user_id = int(user_id_str)
                    user = await user_repository.get_by_id(db, user_id)
                    if user and user.is_active:
                        # التحقق الصارم من إصدار التوكن لمنع الجلسات الشبحية بعد تغيير كلمة المرور أو الإيقاف
                        token_ver = payload.get("ver")
                        if token_ver is not None and hasattr(user, "token_version"):
                            if token_ver != getattr(user, "token_version", 1):
                                logger.info(
                                    "إبطال الجلسة للمستخدم %s لاختلاف إصدار التوكن (%s != %s)",
                                    user.id,
                                    token_ver,
                                    user.token_version,
                                )
                                return None
                        return user
                except ValueError:
                    pass

    # 3. التجديد الصامت (Silent Refresh): إذا انتهى رمز الوصول، نفحص رمز التجديد في الكوكيز
    refresh_cookie = request.cookies.get(settings.REFRESH_COOKIE_NAME)
    if refresh_cookie:
        from nexuscrm.modules.auth.service import auth_service

        try:
            new_access, new_refresh, user = await auth_service.refresh_tokens(db, refresh_cookie)
            request.state.new_tokens = (new_access, new_refresh)
            return user
        except Exception as exc:
            logger.debug("Silent token refresh failed or cookie expired: %s", exc)

    return None


async def get_current_user(
    request: Request,
    current_user: Annotated[User | None, Depends(get_current_user_optional)],
) -> User:
    """
    Enforce authentication, redirecting HTMX/browser requests to login or raising HTTP 401 for API calls.
    """
    if not current_user:
        # إذا كان طلب HTMX
        if request.headers.get("HX-Request"):
            raise HTTPException(
                status_code=status.HTTP_200_OK,
                headers={"HX-Redirect": "/auth/login"},
            )

        # إذا كان طلب واجهة مستخدم (HTML / صفحات الويب وليس API)، نحوله لصفحة تسجيل الدخول
        is_api_request = request.url.path.startswith(
            settings.API_V1_STR
        ) or request.url.path.startswith("/api")
        if not is_api_request:
            raise HTTPException(
                status_code=status.HTTP_303_SEE_OTHER,
                headers={"Location": "/auth/login"},
            )

        # إذا كان طلب API عادي
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="غير مصرح، يرجى تسجيل الدخول أولاً",
        )

    return current_user


async def require_admin(
    current_user: Annotated[User, Depends(get_current_user)],
) -> User:
    """Require the current user to hold the `ADMIN` or `ROOT` role."""
    if current_user.role not in (UserRole.ADMIN, UserRole.ROOT):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="هذه العملية تتطلب صلاحيات مدير النظام (Admin)",
        )
    return current_user


async def require_root(
    current_user: Annotated[User, Depends(get_current_user)],
) -> User:
    """
    Require the current user to hold the `UserRole.ROOT` role.
    Reserved for privileged operations such as hard-purging trash and managing admins.
    """
    if current_user.role != UserRole.ROOT:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="هذه العملية الحساسة حصرية لحساب الجذر الأساسي (Root Superuser)",
        )
    return current_user


async def require_write_permission(
    current_user: Annotated[User, Depends(get_current_user)],
) -> User:
    """Require write permission by rejecting users with the read-only `VIEWER` role."""
    if current_user.role == UserRole.VIEWER:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="حسابك بصفة مراقب فقط ولا يمتلك صلاحية إضافة أو تعديل البيانات",
        )
    return current_user
