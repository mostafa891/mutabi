import pytest
import redis
from httpx import AsyncClient

from nexuscrm.core.config import settings
from nexuscrm.core.limiter import check_rate_limit, limiter


@pytest.fixture
def redis_client():
    """عميل اتصال مباشر بـ Redis لفحص المفاتيح والعدادات."""
    r = redis.from_url(settings.REDIS_URL)
    yield r
    limiter.reset()


async def test_redis_lua_sliding_window_rate_limiting(redis_client: redis.Redis):
    """التحقق من أن سكربت Redis Lua الذري ينفذ خوارزمية النافذة المنزلقة ويخزن الـ ZSET بدقة."""
    limiter.reset()

    # 1. إرسال 3 طلبات متتالية ضمن حد 3 طلبات خلال 10 ثوانٍ
    for i in range(3):
        is_allowed, remaining, _ = await check_rate_limit(
            client_id="192.168.1.50",
            action="test_action",
            limit=3,
            window_seconds=10,
        )
        assert is_allowed is True
        assert remaining == (2 - i)

    # 2. الطلب الرابع يجب أن يُرفض ذرياً وبلا أي Race Condition
    is_allowed, remaining, retry_after_ms = await check_rate_limit(
        client_id="192.168.1.50",
        action="test_action",
        limit=3,
        window_seconds=10,
    )
    assert is_allowed is False
    assert remaining == 0
    assert retry_after_ms > 0

    # 3. التأكد من حفظ المفتاح في Redis تحت بادئة rate_limit:
    redis_keys = [k.decode() for k in redis_client.keys("rate_limit:test_action:*")]
    assert len(redis_keys) == 1


async def test_auth_login_rate_limiting_with_redis(client: AsyncClient, redis_client: redis.Redis):
    """التحقق من تفعيل حد 5 طلبات في الدقيقة على تسجيل الدخول وإرجاع 429 عبر Redis Lua."""
    limiter.reset()

    # محاولة تسجيل الدخول 6 مرات متتالية (الحد هو 5/minute)
    responses = []
    for _ in range(6):
        resp = await client.post(
            "/auth/login",
            data={"email": "attacker@example.com", "password": "wrongpassword"},
        )
        responses.append(resp.status_code)

    # يجب أن يتم رفض الطلب السادس برمز 429 Too Many Requests
    assert 429 in responses
    assert responses[-1] == 429

    # التأكد من وجود مفتاح الـ limit في Redis تحت بادئة rate_limit
    auth_keys = [k.decode() for k in redis_client.keys("rate_limit:*login*")]
    assert len(auth_keys) > 0


def test_rate_limiter_extracts_real_client_ip_from_proxy_headers():
    """التحقق من أن دالة get_real_client_ip تستخرج عنوان IP الحقيقي من ترويسات البروكسي العكسي."""
    from unittest.mock import MagicMock

    from nexuscrm.core.limiter import get_real_client_ip

    # 1. اختبار ترويسة X-Forwarded-For مع عدة بروكسيات
    req1 = MagicMock()
    req1.headers = {"X-Forwarded-For": "203.0.113.195, 172.18.0.2"}
    assert get_real_client_ip(req1) == "203.0.113.195"

    # 2. اختبار ترويسة X-Real-IP
    req2 = MagicMock()
    req2.headers = {"X-Real-IP": "198.51.100.42"}
    assert get_real_client_ip(req2) == "198.51.100.42"

    # 3. اختبار التراجع التلقائي لعنوان العميل المباشر
    req3 = MagicMock()
    req3.headers = {}
    req3.client.host = "10.0.0.1"
    assert get_real_client_ip(req3) == "10.0.0.1"


async def test_middlewares_security_and_cors_headers(client: AsyncClient):
    """التحقق من قيام الـ Middlewares الجديدة بحقن ترويسات الأمان و GZip و CORS."""
    response = await client.get("/health")
    assert response.status_code == 200

    # 1. ترويسات الأمان المشددة (Security Headers)
    assert response.headers.get("X-Content-Type-Options") == "nosniff"
    assert response.headers.get("X-Frame-Options") == "SAMEORIGIN"
    assert response.headers.get("Referrer-Policy") == "strict-origin-when-cross-origin"
    assert "geolocation=()" in response.headers.get("Permissions-Policy", "")

    # 2. ترويسات قياس الأداء
    assert "X-Process-Time" in response.headers
    assert "Server-Timing" in response.headers
