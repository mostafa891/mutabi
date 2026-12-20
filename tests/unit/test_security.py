from datetime import timedelta

from nexuscrm.core.security import (
    create_access_token,
    decode_access_token,
    hash_password,
    verify_password,
)


def test_password_hashing_and_verification():
    """التحقق من صحة تشفير كلمة المرور وتطابقها عبر Argon2id."""
    password = "MySecurePassword123!"
    hashed = hash_password(password)

    # يجب أن يبدأ الهاش بتوقيع خوارزمية Argon2id
    assert hashed.startswith("$argon2id$")
    # التحقق من أن كلمة المرور الصحيحة تعيد True
    assert verify_password(password, hashed) is True
    # التحقق من أن كلمة المرور الخاطئة تعيد False
    assert verify_password("WrongPassword123!", hashed) is False


def test_argon2id_unique_salts():
    """التأكد من أن تشفير نفس كلمة المرور مرتين ينتج هاشين مختلفين (الملح العشوائي Salt)."""
    password = "SamePassword123!"
    hash1 = hash_password(password)
    hash2 = hash_password(password)

    assert hash1 != hash2
    assert verify_password(password, hash1) is True
    assert verify_password(password, hash2) is True


def test_jwt_create_and_decode_valid_token():
    """التحقق من إنشاء رمز JWT وفك تشفيره واسترجاع معرف المستخدم."""
    user_id = 42
    token = create_access_token(subject=user_id)

    payload = decode_access_token(token)
    assert payload is not None
    assert payload["sub"] == str(user_id)
    assert "exp" in payload
    assert "iat" in payload


def test_jwt_expired_token():
    """التحقق من رفض الرمز المنتهي الصلاحية."""
    user_id = 42
    # توكن انتهت صلاحيته قبل 5 دقائق
    expired_token = create_access_token(
        subject=user_id,
        expires_delta=timedelta(minutes=-5),
    )

    payload = decode_access_token(expired_token)
    assert payload is None


def test_jwt_tampered_token():
    """التحقق من رفض الرموز المعدلة أو غير الصالحة."""
    valid_token = create_access_token(subject=1)
    tampered_token = valid_token[:-4] + "fake"

    payload = decode_access_token(tampered_token)
    assert payload is None

    # نص عشوائي لا يمثل JWT
    assert decode_access_token("not.a.valid.jwt.token") is None
