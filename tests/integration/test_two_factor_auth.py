import pyotp
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from nexuscrm.core.config import settings
from nexuscrm.core.security import decode_2fa_pre_auth_token
from nexuscrm.modules.auth.models import User


async def test_two_factor_setup_and_verify_flow(
    client: AsyncClient, test_user: User, db_session: AsyncSession
):
    """التحقق من مسار إعداد وتفعيل المصادقة الثنائية (Setup -> Verify 6 Digits -> Backup Codes)."""
    # 1. تسجيل الدخول العادي للحساب
    login_resp = await client.post(
        "/auth/login",
        data={"email": test_user.email, "password": "TestSecret123!"},
        follow_redirects=False,
    )
    assert login_resp.status_code == 303
    client.cookies.set(settings.COOKIE_NAME, login_resp.cookies[settings.COOKIE_NAME])

    # 2. طلب نافذة الإعداد (Setup Modal)
    setup_resp = await client.get("/profile/2fa/setup", headers={"HX-Request": "true"})
    assert setup_resp.status_code == 200
    assert "<svg" in setup_resp.text

    # تحديث كائن المستخدم من قاعدة البيانات لقراءة الـ totp_secret المؤقت
    await db_session.refresh(test_user)
    assert test_user.totp_secret is not None
    assert test_user.is_2fa_enabled is False

    # 3. محاولة تأكيد التفعيل برمز خاطئ (يجب أن يفشل)
    fail_verify = await client.post(
        "/profile/2fa/verify",
        data={"code": "000000"},
        headers={"HX-Request": "true"},
    )
    assert fail_verify.status_code == 400

    # 4. تأكيد التفعيل برمز TOTP صالح مولّد من pyotp
    totp = pyotp.TOTP(test_user.totp_secret)
    valid_code = totp.now()

    success_verify = await client.post(
        "/profile/2fa/verify",
        data={"code": valid_code},
        headers={"HX-Request": "true"},
    )
    assert success_verify.status_code == 200
    assert "showToast" in success_verify.headers.get("HX-Trigger", "")

    # التأكد من تفعيل الـ 2FA في قاعدة البيانات وتوليد 8 أكواد طوارئ
    await db_session.refresh(test_user)
    assert test_user.is_2fa_enabled is True
    assert len(test_user.backup_codes) == 8


async def test_two_factor_login_challenge_and_verify(
    client: AsyncClient, test_user: User, db_session: AsyncSession
):
    """التحقق من مطالبة تسجيل الدخول بـ 2FA عند تفعيلها ونجاح الدخول برمز TOTP."""
    # تفعيل الـ 2FA للحساب مسبقاً
    secret = pyotp.random_base32()
    test_user.totp_secret = secret
    test_user.is_2fa_enabled = True
    test_user.backup_codes = ["TESTCD01", "TESTCD02"]
    await db_session.commit()
    await db_session.refresh(test_user)

    # 1. محاولة تسجيل الدخول بكلمة المرور
    login_resp = await client.post(
        "/auth/login",
        data={"email": test_user.email, "password": "TestSecret123!"},
        headers={"HX-Request": "true"},
    )
    assert login_resp.status_code == 200
    # يجب أن يرجع نموذج 2FA ومعه الـ pre_auth_token
    assert 'name="pre_auth_token"' in login_resp.text
    assert "#login-form" in login_resp.headers.get("HX-Retarget", "")

    # استخراج الـ pre_auth_token
    import re

    token_match = re.search(r'name="pre_auth_token"\s+value="([^"]+)"', login_resp.text)
    assert token_match is not None
    pre_auth_token = token_match.group(1)

    payload = decode_2fa_pre_auth_token(pre_auth_token)
    assert payload is not None
    assert payload["sub"] == str(test_user.id)

    # 2. إرسال كود TOTP خاطئ
    fail_resp = await client.post(
        "/auth/login/2fa",
        data={"pre_auth_token": pre_auth_token, "code": "999999"},
        headers={"HX-Request": "true"},
    )
    assert fail_resp.status_code == 400

    # 3. إرسال كود TOTP صحيح
    valid_code = pyotp.TOTP(secret).now()
    success_resp = await client.post(
        "/auth/login/2fa",
        data={"pre_auth_token": pre_auth_token, "code": valid_code},
        headers={"HX-Request": "true"},
    )
    assert success_resp.status_code == 200
    assert success_resp.headers.get("HX-Redirect") == "/"
    assert settings.COOKIE_NAME in success_resp.cookies


async def test_two_factor_login_with_backup_code(
    client: AsyncClient, test_user: User, db_session: AsyncSession
):
    """التحقق من إمكانية الدخول باستخدام كود طوارئ واستهلاكه لمرة واحدة فقط."""
    secret = pyotp.random_base32()
    test_user.totp_secret = secret
    test_user.is_2fa_enabled = True
    test_user.backup_codes = ["BACKUP99", "BACKUP88"]
    await db_session.commit()

    # طلب تسجيل الدخول للحصول على pre_auth_token
    login_resp = await client.post(
        "/auth/login",
        data={"email": test_user.email, "password": "TestSecret123!"},
        headers={"HX-Request": "true"},
    )
    import re

    token_match = re.search(r'name="pre_auth_token"\s+value="([^"]+)"', login_resp.text)
    pre_auth_token = token_match.group(1)

    # الدخول بكود الطوارئ BACKUP99
    resp = await client.post(
        "/auth/login/2fa",
        data={"pre_auth_token": pre_auth_token, "code": "BACKUP99"},
        headers={"HX-Request": "true"},
    )
    assert resp.status_code == 200
    assert resp.headers.get("HX-Redirect") == "/"

    # التأكد من استهلاك الكود من قاعدة البيانات
    await db_session.refresh(test_user)
    assert "BACKUP99" not in test_user.backup_codes
    assert "BACKUP88" in test_user.backup_codes


async def test_two_factor_disable_flow(
    client: AsyncClient, test_user: User, db_session: AsyncSession
):
    """التحقق من إلغاء تفعيل المصادقة الثنائية بعد التحقق من كلمة المرور."""
    test_user.is_2fa_enabled = True
    test_user.totp_secret = "TESTSECRET"
    test_user.backup_codes = ["CODE1"]
    await db_session.commit()

    # تسجيل الدخول للحصول على كوكي الجلسة
    login_resp = await client.post(
        "/auth/login",
        data={"email": test_user.email, "password": "TestSecret123!"},
        headers={"HX-Request": "true"},
    )
    import re

    token_match = re.search(r'name="pre_auth_token"\s+value="([^"]+)"', login_resp.text)
    valid_code = pyotp.TOTP("TESTSECRET").now()
    verify_resp = await client.post(
        "/auth/login/2fa",
        data={"pre_auth_token": token_match.group(1), "code": valid_code},
        headers={"HX-Request": "true"},
    )
    client.cookies.set(settings.COOKIE_NAME, verify_resp.cookies[settings.COOKIE_NAME])

    # 1. محاولة الإلغاء بكلمة مرور خاطئة
    fail_disable = await client.post(
        "/profile/2fa/disable",
        data={"current_password": "WrongPassword123!"},
        headers={"HX-Request": "true"},
    )
    assert fail_disable.status_code == 400

    # 2. الإلغاء بكلمة المرور الصحيحة
    success_disable = await client.post(
        "/profile/2fa/disable",
        data={"current_password": "TestSecret123!"},
        headers={"HX-Request": "true"},
    )
    assert success_disable.status_code == 200
    assert "showToast" in success_disable.headers.get("HX-Trigger", "")

    # التأكد من إيقاف الـ 2FA في قاعدة البيانات
    await db_session.refresh(test_user)
    assert test_user.is_2fa_enabled is False
    assert test_user.totp_secret is None
    assert test_user.backup_codes == []
