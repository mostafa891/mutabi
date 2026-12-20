import pyotp

from nexuscrm.modules.auth.totp_service import two_factor_service


def test_generate_setup_data():
    """التحقق من توليد مفتاح سري ورسم QR كـ SVG نظيف متوافق مع معيار RFC 6238."""
    data = two_factor_service.generate_setup_data("admin@nexuscrm.com")
    assert "secret" in data
    assert "qr_svg" in data
    assert "<svg" in data["qr_svg"]
    assert "</svg>" in data["qr_svg"]
    # التأكد من أن المفتاح هو Base32 صالح مكون من 32 حرفاً
    assert len(data["secret"]) == 32
    assert "Mutabi" in data["uri"]


def test_verify_code_success_and_failure():
    """التحقق من صحة فحص الكود الزمني (TOTP)."""
    secret = pyotp.random_base32()
    totp = pyotp.TOTP(secret)
    valid_code = totp.now()

    # الكود الحالي صحيح
    assert two_factor_service.verify_code(secret, valid_code) is True

    # الكود الخاطئ أو العشوائي غير مقبول
    assert two_factor_service.verify_code(secret, "000000") is False
    assert two_factor_service.verify_code(secret, "abcdef") is False
    assert two_factor_service.verify_code(None, valid_code) is False
    assert two_factor_service.verify_code(secret, "") is False


def test_backup_codes_generation_and_consumption():
    """التحقق من توليد أكواد الطوارئ واستهلاكها لمرة واحدة فقط (Single-use)."""
    codes = two_factor_service.generate_backup_codes(count=8)
    assert len(codes) == 8
    # التأكد من أن جميع الأكواد فريدة
    assert len(set(codes)) == 8

    # تجربة استهلاك كود صالح
    target_code = codes[2]
    matched, remaining = two_factor_service.verify_and_consume_backup_code(codes, target_code)
    assert matched is True
    assert len(remaining) == 7
    assert target_code not in remaining

    # محاولة إعادة استخدام الكود المستهلك: يجب رفضه
    second_match, still_remaining = two_factor_service.verify_and_consume_backup_code(
        remaining, target_code
    )
    assert second_match is False
    assert len(still_remaining) == 7

    # كود خاطئ تماماً
    wrong_match, _ = two_factor_service.verify_and_consume_backup_code(remaining, "INVALID1")
    assert wrong_match is False
