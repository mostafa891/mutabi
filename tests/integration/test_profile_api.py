import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from nexuscrm.core.config import settings
from nexuscrm.core.security import create_access_token, verify_password
from nexuscrm.modules.auth.models import User
from nexuscrm.modules.auth.repository import user_repository


@pytest.fixture
def auth_client(client: AsyncClient, test_user: User) -> AsyncClient:
    """عميل HTTP مصادق بهوية test_user."""
    token = create_access_token(subject=test_user.id)
    client.cookies.set(settings.COOKIE_NAME, token)
    return client


async def test_profile_page_renders_authenticated(auth_client: AsyncClient, test_user: User):
    """التحقق من أن صفحة الملف الشخصي GET /profile تُعرض بنجاح كود 200 للمستخدم المسجل."""
    response = await auth_client.get("/profile")
    assert response.status_code == 200
    assert "text/html" in response.headers.get("content-type", "")
    assert test_user.full_name in response.text
    assert test_user.email in response.text


async def test_profile_page_redirects_unauthenticated(client: AsyncClient):
    """التحقق من أن محاولة الدخول لصفحة الملف الشخصي بدون توكن توجه تلقائياً إلى صفحة الدخول."""
    response = await client.get("/profile", follow_redirects=False)
    assert response.status_code == 303
    assert response.headers["location"] == "/auth/login"


async def test_update_profile_info_success(
    auth_client: AsyncClient, test_user: User, db_session: AsyncSession
):
    """التحقق من تحديث الاسم عبر PATCH /profile/info بنجاح."""
    response = await auth_client.patch(
        "/profile/info",
        data={"full_name": "الاسم المحدث للموظف"},
        headers={"HX-Request": "true"},
    )
    assert response.status_code == 200
    assert "showToast" in response.headers.get("HX-Trigger", "")

    # التأكد من التحديث الفعلي في قاعدة البيانات
    updated = await user_repository.get_by_id(db_session, test_user.id)
    assert updated is not None
    assert updated.full_name == "الاسم المحدث للموظف"


async def test_update_profile_info_empty_name(auth_client: AsyncClient, test_user: User):
    """التحقق من رفض تحديث الملف الشخصي عند إرسال اسم فارغ."""
    response = await auth_client.patch(
        "/profile/info",
        data={"full_name": "   "},
        headers={"HX-Request": "true"},
    )
    assert response.status_code == 400


async def test_change_password_success(
    auth_client: AsyncClient, test_user: User, db_session: AsyncSession
):
    """التحقق من تغيير كلمة المرور بنجاح والتأكد من تجزئتها الجديدة."""
    new_secret = "BrandNewSecret2026!"
    response = await auth_client.post(
        "/profile/password",
        data={
            "current_password": "TestSecret123!",
            "new_password": new_secret,
            "confirm_password": new_secret,
        },
        headers={"HX-Request": "true"},
    )
    assert response.status_code == 200
    assert "showToast" in response.headers.get("HX-Trigger", "")

    # التحقق من أن كلمة المرور الجديدة تعمل وأن القديمة تم استبدالها
    updated = await user_repository.get_by_id(db_session, test_user.id)
    assert updated is not None
    assert verify_password(new_secret, updated.hashed_password)
    assert not verify_password("TestSecret123!", updated.hashed_password)


async def test_change_password_wrong_current(auth_client: AsyncClient, test_user: User):
    """التحقق من رفض تغيير كلمة المرور عند إدخال كلمة مرور حالية خاطئة."""
    response = await auth_client.post(
        "/profile/password",
        data={
            "current_password": "WrongPassword123!",
            "new_password": "BrandNewSecret2026!",
            "confirm_password": "BrandNewSecret2026!",
        },
        headers={"HX-Request": "true"},
    )
    assert response.status_code == 400


async def test_change_password_mismatch(auth_client: AsyncClient, test_user: User):
    """التحقق من رفض تغيير كلمة المرور عند عدم تطابق كلمة المرور الجديدة وتأكيدها."""
    response = await auth_client.post(
        "/profile/password",
        data={
            "current_password": "TestSecret123!",
            "new_password": "BrandNewSecret2026!",
            "confirm_password": "DifferentPassword2026!",
        },
        headers={"HX-Request": "true"},
    )
    assert response.status_code == 400


async def test_revoke_other_sessions(auth_client: AsyncClient, test_user: User):
    """التحقق من استدعاء إنهاء الجلسات الأخرى بنجاح."""
    response = await auth_client.post(
        "/profile/revoke-other-sessions",
        headers={"HX-Request": "true"},
    )
    assert response.status_code == 204
    assert "showToast" in response.headers.get("HX-Trigger", "")
