from httpx import AsyncClient

from nexuscrm.core.config import settings
from nexuscrm.modules.auth.models import User


async def test_login_page_renders(client: AsyncClient):
    """التحقق من أن صفحة تسجيل الدخول GET /auth/login تُعرض بنجاح كود 200 بصيغة HTML."""
    response = await client.get("/auth/login")
    assert response.status_code == 200
    assert "text/html" in response.headers.get("content-type", "")
    assert "تسجيل الدخول" in response.text


async def test_login_web_form_success(client: AsyncClient, test_user: User):
    """التحقق من تسجيل الدخول عبر Form عادي: ينتج توجيه 303 وتعيين HttpOnly Cookie."""
    response = await client.post(
        "/auth/login",
        data={"email": test_user.email, "password": "TestSecret123!"},
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert response.headers["location"] == "/"
    assert settings.COOKIE_NAME in response.cookies


async def test_login_htmx_success(client: AsyncClient, test_user: User):
    """التحقق من تسجيل الدخول عبر طلب HTMX: ينتج كود 200 مع ترويسة HX-Redirect وتعيين الـ Cookie."""
    response = await client.post(
        "/auth/login",
        data={"email": test_user.email, "password": "TestSecret123!"},
        headers={"HX-Request": "true"},
    )
    assert response.status_code == 200
    assert response.headers.get("HX-Redirect") == "/"
    assert settings.COOKIE_NAME in response.cookies


async def test_login_web_form_wrong_password(client: AsyncClient, test_user: User):
    """التحقق من رفض كلمة المرور الخاطئة عبر نموذج الويب العادي بكود 400."""
    response = await client.post(
        "/auth/login",
        data={"email": test_user.email, "password": "WrongPassword999!"},
    )
    assert response.status_code == 400
    assert "البريد الإلكتروني أو كلمة المرور غير صحيحة" in response.text
    assert settings.COOKIE_NAME not in response.cookies


async def test_login_htmx_wrong_password(client: AsyncClient, test_user: User):
    """التحقق من رفض كلمة المرور الخاطئة عبر HTMX: يرجع فقط مكون التنبيه alert.html بكود 400."""
    response = await client.post(
        "/auth/login",
        data={"email": test_user.email, "password": "WrongPassword999!"},
        headers={"HX-Request": "true"},
    )
    assert response.status_code == 400
    # التأكد من إرجاع مكون التنبيه الصغير وليس كامل الصفحة
    assert "alert alert-error" in response.text
    assert "البريد الإلكتروني أو كلمة المرور غير صحيحة" in response.text


async def test_oauth2_token_endpoint_success(client: AsyncClient, test_user: User):
    """التحقق من مسار معيار OAuth2 الرسمي POST /auth/token المخصص لـ API و Swagger UI."""
    response = await client.post(
        "/auth/token",
        data={"username": test_user.email, "password": "TestSecret123!"},
    )
    assert response.status_code == 200
    data = response.json()
    assert "access_token" in data
    assert data["token_type"] == "bearer"


async def test_oauth2_token_endpoint_wrong_credentials(client: AsyncClient, test_user: User):
    """التحقق من رفض التوثيق الخاطئ لمسار OAuth2 API بكود 401 وفق المعيار الرسمي."""
    response = await client.post(
        "/auth/token",
        data={"username": test_user.email, "password": "WrongPassword999!"},
    )
    assert response.status_code == 401
    assert response.headers.get("WWW-Authenticate") == "Bearer"
    assert "detail" in response.json()


async def test_logout(client: AsyncClient, test_user: User):
    """التحقق من تسجيل الخروج وحذف الـ Cookie والتوجيه إلى صفحة الدخول."""
    # تسجيل الدخول أولاً للحصول على الكوكي
    login_resp = await client.post(
        "/auth/login",
        data={"email": test_user.email, "password": "TestSecret123!"},
        follow_redirects=False,
    )
    cookie_value = login_resp.cookies[settings.COOKIE_NAME]

    # طلب تسجيل الخروج
    client.cookies.set(settings.COOKIE_NAME, cookie_value)
    logout_resp = await client.get("/auth/logout", follow_redirects=False)

    assert logout_resp.status_code == 303
    assert logout_resp.headers["location"] == "/auth/login"
    # التحقق من أن الكوكي تم مسحه (تم ضبطه بقيمة فارغة أو انتهاء صلاحية)
    set_cookie = logout_resp.headers.get("set-cookie", "")
    assert (
        f'{settings.COOKIE_NAME}=""' in set_cookie
        or f"{settings.COOKIE_NAME}=;" in set_cookie
        or "Max-Age=0" in set_cookie
    )


async def test_rate_limiting_blocks_after_5_attempts(client: AsyncClient, test_user: User):
    """
    التحقق من حظر الـ Rate Limiter للمهاجمين:
    أول 5 محاولات فاشلة تمر (كود 400)، والمحاولة السادسة تُحظر تلقائياً بكود 429 Too Many Requests.
    """
    unique_ip = "198.51.100.99"
    for attempt in range(1, 6):
        resp = await client.post(
            "/auth/login",
            data={"email": test_user.email, "password": "WrongPassword!"},
            headers={"HX-Request": "true", "X-Forwarded-For": unique_ip},
        )
        assert resp.status_code == 400, (
            f"المحاولة {attempt} كان يجب أن تمر كـ 400 لكن رجعت {resp.status_code}"
        )

    # المحاولة السادسة: يجب حظرها بواسطة محدد الطلبات الذري (Redis Lua Rate Limiter) فوراً قبل تشغيل Argon2id
    rate_limited_resp = await client.post(
        "/auth/login",
        data={"email": test_user.email, "password": "WrongPassword!"},
        headers={"HX-Request": "true", "X-Forwarded-For": unique_ip},
    )
    assert rate_limited_resp.status_code == 429
    assert "تم تجاوز عدد المحاولات المسموح بها" in rate_limited_resp.text
    assert "alert alert-warning" in rate_limited_resp.text


async def test_refresh_token_rotation_and_cookies(client: AsyncClient, test_user: User):
    """التحقق من تدوير رمز التجديد (Token Rotation) والحصول على كوكيز جديدة بنجاح."""
    # تسجيل الدخول
    login_resp = await client.post(
        "/auth/login",
        data={"email": test_user.email, "password": "TestSecret123!"},
        follow_redirects=False,
    )
    assert login_resp.status_code == 303
    old_refresh = login_resp.cookies.get(settings.REFRESH_COOKIE_NAME)
    assert old_refresh is not None

    # طلب التجديد
    client.cookies.set(settings.REFRESH_COOKIE_NAME, old_refresh)
    refresh_resp = await client.post("/auth/refresh")
    assert refresh_resp.status_code == 200
    data = refresh_resp.json()
    assert "access_token" in data
    assert "refresh_token" in data
    assert data["refresh_token"] != old_refresh

    # محاولة استخدام رمز التجديد القديم مجدداً: يجب رفضه فوراً بكود 401
    client.cookies.set(settings.REFRESH_COOKIE_NAME, old_refresh)
    stolen_replay_resp = await client.post("/auth/refresh")
    assert stolen_replay_resp.status_code == 401


async def test_silent_refresh_flow(client: AsyncClient, test_user: User):
    """التحقق من التجديد الصامت (Silent Refresh) عند انتهاء Access Token واستمرار الجلسة."""
    login_resp = await client.post(
        "/auth/login",
        data={"email": test_user.email, "password": "TestSecret123!"},
        follow_redirects=False,
    )
    refresh_val = login_resp.cookies.get(settings.REFRESH_COOKIE_NAME)

    # نحذف access_token ونبقي refresh_token فقط (محاكاة لانتهاء الـ access_token)
    client.cookies.clear()
    client.cookies.set(settings.REFRESH_COOKIE_NAME, refresh_val)

    # الوصول لصفحة محمية
    protected_resp = await client.get("/")
    assert protected_resp.status_code == 200
    assert "لوحة التحكم" in protected_resp.text
    # التأكد من أن الميدلوير أرفق access_token جديد في الكوكيز
    assert settings.COOKIE_NAME in protected_resp.cookies


async def test_refresh_token_revoked_on_logout(client: AsyncClient, test_user: User):
    """التحقق من إلغاء رمز التجديد من Redis عند تسجيل الخروج."""
    login_resp = await client.post(
        "/auth/login",
        data={"email": test_user.email, "password": "TestSecret123!"},
        follow_redirects=False,
    )
    refresh_val = login_resp.cookies.get(settings.REFRESH_COOKIE_NAME)

    # تسجيل الخروج
    client.cookies.set(settings.COOKIE_NAME, login_resp.cookies[settings.COOKIE_NAME])
    client.cookies.set(settings.REFRESH_COOKIE_NAME, refresh_val)
    logout_resp = await client.get("/auth/logout", follow_redirects=False)
    assert logout_resp.status_code == 303

    # محاولة تجديد التوكن بعد تسجيل الخروج: يجب أن تفشل 401
    client.cookies.clear()
    client.cookies.set(settings.REFRESH_COOKIE_NAME, refresh_val)
    failed_refresh = await client.post("/auth/refresh")
    assert failed_refresh.status_code == 401


async def test_profile_page_unauthenticated_redirect(client: AsyncClient):
    """التحقق من أن محاولة الدخول لصفحة الملف الشخصي بدون تسجيل دخول تعيد التوجيه إلى /auth/login."""
    response = await client.get("/profile", follow_redirects=False)
    assert response.status_code == 303
    assert "/auth/login" in response.headers["location"]


async def test_profile_page_authenticated(client: AsyncClient, test_user: User):
    """التحقق من عرض صفحة إعدادات الحساب بنجاح (كود 200) للمستخدم المسجل."""
    # تسجيل الدخول أولاً
    login_resp = await client.post(
        "/auth/login",
        data={"email": test_user.email, "password": "TestSecret123!"},
        follow_redirects=False,
    )
    client.cookies.set(settings.COOKIE_NAME, login_resp.cookies[settings.COOKIE_NAME])

    response = await client.get("/profile")
    assert response.status_code == 200
    assert "text/html" in response.headers.get("content-type", "")
    assert test_user.email in response.text
    assert "إعدادات الحساب" in response.text or "Account Settings" in response.text


async def test_profile_update_info(client: AsyncClient, test_user: User):
    """التحقق من تحديث الاسم الكامل للمستخدم عبر PATCH /profile/info."""
    login_resp = await client.post(
        "/auth/login",
        data={"email": test_user.email, "password": "TestSecret123!"},
        follow_redirects=False,
    )
    client.cookies.set(settings.COOKIE_NAME, login_resp.cookies[settings.COOKIE_NAME])

    patch_resp = await client.patch(
        "/profile/info",
        data={"full_name": "Updated Name Specialist"},
        headers={"HX-Request": "true"},
    )
    assert patch_resp.status_code == 200
    assert "showToast" in patch_resp.headers.get("HX-Trigger", "")

    # التأكد من تحديث الاسم عبر إعادة جلب صفحة البروفايل
    profile_resp = await client.get("/profile")
    assert "Updated Name Specialist" in profile_resp.text


async def test_profile_change_password_success(client: AsyncClient, test_user: User):
    """التحقق من نجاح تغيير كلمة المرور عبر POST /profile/password وتأكيد تسجيل الدخول بالجديدة."""
    login_resp = await client.post(
        "/auth/login",
        data={"email": test_user.email, "password": "TestSecret123!"},
        follow_redirects=False,
    )
    client.cookies.set(settings.COOKIE_NAME, login_resp.cookies[settings.COOKIE_NAME])

    resp = await client.post(
        "/profile/password",
        data={
            "current_password": "TestSecret123!",
            "new_password": "NewSecretPassword456!",
            "confirm_password": "NewSecretPassword456!",
        },
        headers={"HX-Request": "true"},
    )
    assert resp.status_code == 200
    assert "showToast" in resp.headers.get("HX-Trigger", "")

    # التأكد من قبول كلمة المرور الجديدة في تسجيل الدخول
    client.cookies.clear()
    new_login_resp = await client.post(
        "/auth/login",
        data={"email": test_user.email, "password": "NewSecretPassword456!"},
        follow_redirects=False,
    )
    assert new_login_resp.status_code == 303
    assert settings.COOKIE_NAME in new_login_resp.cookies


async def test_profile_change_password_wrong_current(client: AsyncClient, test_user: User):
    """التحقق من رفض تغيير كلمة المرور عند إدخال كلمة مرور حالية خاطئة."""
    login_resp = await client.post(
        "/auth/login",
        data={"email": test_user.email, "password": "TestSecret123!"},
        follow_redirects=False,
    )
    client.cookies.set(settings.COOKIE_NAME, login_resp.cookies[settings.COOKIE_NAME])

    resp = await client.post(
        "/profile/password",
        data={
            "current_password": "WrongCurrentPassword!",
            "new_password": "NewSecretPassword456!",
            "confirm_password": "NewSecretPassword456!",
        },
        headers={"HX-Request": "true"},
    )
    assert resp.status_code == 400
    assert "alert alert-error" in resp.text


async def test_profile_change_password_mismatch(client: AsyncClient, test_user: User):
    """التحقق من رفض تغيير كلمة المرور عند عدم تطابق كلمة المرور الجديدة وتأكيدها."""
    login_resp = await client.post(
        "/auth/login",
        data={"email": test_user.email, "password": "TestSecret123!"},
        follow_redirects=False,
    )
    client.cookies.set(settings.COOKIE_NAME, login_resp.cookies[settings.COOKIE_NAME])

    resp = await client.post(
        "/profile/password",
        data={
            "current_password": "TestSecret123!",
            "new_password": "NewSecretPassword456!",
            "confirm_password": "DifferentConfirmationPassword789!",
        },
        headers={"HX-Request": "true"},
    )
    assert resp.status_code == 400
    assert "alert alert-error" in resp.text


async def test_profile_revoke_other_sessions(client: AsyncClient, test_user: User):
    """التحقق من إمكانية إنهاء الجلسات الأخرى دون مقاطعة الجلسة الحالية للمستخدم."""
    login_resp = await client.post(
        "/auth/login",
        data={"email": test_user.email, "password": "TestSecret123!"},
        follow_redirects=False,
    )
    client.cookies.set(settings.COOKIE_NAME, login_resp.cookies[settings.COOKIE_NAME])

    resp = await client.post(
        "/profile/revoke-other-sessions",
        headers={"HX-Request": "true"},
    )
    assert resp.status_code == 204
    assert "showToast" in resp.headers.get("HX-Trigger", "")


def _create_test_invite_token(email: str) -> str:
    """توليد رمز دعوة معتمد لاختبارات التسجيل المغلق (Invite-Only)."""
    from datetime import UTC, datetime, timedelta

    import jwt

    payload = {
        "sub": "invite",
        "email": email.strip().lower(),
        "scope": "invite",
        "exp": datetime.now(UTC) + timedelta(days=1),
    }
    return jwt.encode(payload, settings.SECRET_KEY, algorithm=settings.JWT_ALGORITHM)


async def test_register_page_renders(client: AsyncClient):
    """التحقق من أن صفحة إنشاء الحساب GET /auth/register تعرض بنجاح بكود 200."""
    invite = _create_test_invite_token("invited@example.com")
    response = await client.get(f"/auth/register?token={invite}")
    assert response.status_code == 200
    assert "text/html" in response.headers.get("content-type", "")
    assert "إنشاء حساب جديد" in response.text


async def test_register_passwords_mismatch(client: AsyncClient):
    """التحقق من رفض التسجيل عند عدم تطابق كلمتي المرور."""
    email = "sara.mismatch@example.com"
    response = await client.post(
        "/auth/register",
        data={
            "full_name": "سارة أحمد",
            "email": email,
            "password": "Password123!",
            "confirm_password": "DifferentPassword123!",
            "invite_token": _create_test_invite_token(email),
        },
        headers={"HX-Request": "true"},
    )
    assert response.status_code == 400
    assert "غير متطابقتين" in response.text


async def test_register_success(client: AsyncClient):
    """التحقق من نجاح إنشاء الحساب وتسجيل الدخول المباشر للمستخدم الجديد."""
    new_email = "new.user.success@example.com"
    response = await client.post(
        "/auth/register",
        data={
            "full_name": "خالد المنصور",
            "email": new_email,
            "password": "StrongPassword123!",
            "confirm_password": "StrongPassword123!",
            "invite_token": _create_test_invite_token(new_email),
        },
        headers={"HX-Request": "true"},
    )
    assert response.status_code == 200
    assert response.headers.get("HX-Redirect") == "/"
    assert settings.COOKIE_NAME in response.cookies
    assert "showToast" in response.headers.get("HX-Trigger", "")


async def test_register_duplicate_email(client: AsyncClient, test_user: User):
    """التحقق من منع تسجيل بريد إلكتروني موجود مسبقاً في النظام."""
    response = await client.post(
        "/auth/register",
        data={
            "full_name": "مستخدم مكرر",
            "email": test_user.email,
            "password": "Password123!",
            "confirm_password": "Password123!",
            "invite_token": _create_test_invite_token(test_user.email),
        },
        headers={"HX-Request": "true"},
    )
    assert response.status_code == 400
    assert "مسجل مسبقاً" in response.text
