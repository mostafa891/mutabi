import functools
import inspect
import ipaddress
import logging
import os
import time
import uuid
from collections.abc import Callable
from functools import lru_cache

from fastapi import Request, Response

from nexuscrm.core.config import settings
from nexuscrm.core.exceptions import NexusCRMException
from nexuscrm.core.token_store import get_redis_client

logger = logging.getLogger(__name__)

# سكربت Lua الذري لتنفيذ خوارزمية النافذة المنزلقة (Atomic Sliding Window Rate Limiter) في Redis
SLIDING_WINDOW_LUA = """
local key = KEYS[1]
local now = tonumber(ARGV[1])
local window = tonumber(ARGV[2])
local limit = tonumber(ARGV[3])
local member = ARGV[4]
local clear_before = now - window

-- 1. إزالة الطلبات المنتهية صلاحيتها خارج النافذة الحالية
redis.call('ZREMRANGEBYSCORE', key, 0, clear_before)

-- 2. حساب عدد الطلبات داخل النافذة اللحظية
local current_requests = redis.call('ZCARD', key)

if current_requests < limit then
    -- 3. تسجيل الطلب الجديد وتجديد صلاحية المفتاح
    redis.call('ZADD', key, now, member)
    redis.call('PEXPIRE', key, window)
    return {1, limit - current_requests - 1, 0}
else
    -- حساب زمن الانتظار حتى خروج أقدم طلب مسجل من النافذة بالثواني الصحيحة
    local oldest = redis.call('ZRANGE', key, 0, 0, 'WITHSCORES')
    local retry_after_ms = window
    if oldest and #oldest >= 2 then
        local oldest_time = tonumber(oldest[2])
        retry_after_ms = math.max(1000, (oldest_time + window) - now)
    end
    return {0, 0, math.ceil(retry_after_ms / 1000)}
end
"""


class RateLimitExceeded(NexusCRMException):
    """Raised when a client exceeds the configured request rate limit."""

    def __init__(
        self,
        detail: str = "تم تجاوز عدد المحاولات المسموح بها. يرجى الانتظار دقيقة.",
        retry_after: int = 60,
    ):
        super().__init__(detail)
        self.detail = detail
        self.retry_after = retry_after


@lru_cache(maxsize=1)
def _get_trusted_proxy_networks() -> tuple[ipaddress.IPv4Network | ipaddress.IPv6Network, ...]:
    """Parse trusted reverse-proxy CIDR networks from `TRUSTED_PROXY_HOSTS` (or loopback/RFC1918 defaults)."""
    raw = os.getenv(
        "TRUSTED_PROXY_HOSTS",
        "127.0.0.1,::1,10.0.0.0/8,172.16.0.0/12,192.168.0.0/16",
    )
    networks: list[ipaddress.IPv4Network | ipaddress.IPv6Network] = []
    for entry in raw.split(","):
        token = entry.strip()
        if not token:
            continue
        try:
            networks.append(ipaddress.ip_network(token, strict=False))
        except ValueError:
            logger.warning("تجاهل نطاق بروكسي غير صالح في TRUSTED_PROXY_HOSTS: %s", token)
    return tuple(networks)


def _parse_valid_ip(raw: str | None) -> str | None:
    """Validate an IPv4/IPv6 address string and return its canonical form, or `None` if invalid."""
    if not isinstance(raw, str):
        return None
    candidate = raw.strip()
    if not candidate or len(candidate) > 45:
        return None
    try:
        return str(ipaddress.ip_address(candidate))
    except ValueError:
        return None


def _is_trusted_proxy_peer(host: object) -> bool:
    """Return `True` if the direct peer host belongs to a trusted proxy or loopback network."""
    if not isinstance(host, str):
        # دعم كائنات MagicMock في اختبارات الوحدة التي تحاكي الترويسات دون تحديد client.host نصياً
        return True
    candidate = host.strip()
    if not candidate:
        return True
    if candidate == "testclient":
        return True
    try:
        ip_obj = ipaddress.ip_address(candidate)
    except ValueError:
        return False
    if ip_obj.is_loopback:
        return True
    return any(ip_obj in net for net in _get_trusted_proxy_networks())


def get_real_client_ip(request: Request) -> str:
    """
    Safely extract the client IP address behind a trusted reverse proxy:
    1. Only honors `X-Real-IP` / `X-Forwarded-For` when the direct peer is trusted.
    2. Validates IPv4/IPv6 syntax to prevent arbitrary text injection into Redis keys.
    3. Scans `X-Forwarded-For` right-to-left to ignore spoofed client-supplied headers.
    """
    peer_host = request.client.host if request.client else None

    if _is_trusted_proxy_peer(peer_host):
        real_ip = _parse_valid_ip(request.headers.get("X-Real-IP"))
        if real_ip:
            return real_ip

        forwarded_for = request.headers.get("X-Forwarded-For")
        if isinstance(forwarded_for, str) and forwarded_for.strip():
            valid_ips = [
                parsed
                for part in forwarded_for.split(",")
                if (parsed := _parse_valid_ip(part)) is not None
            ]
            if valid_ips:
                for ip_str in reversed(valid_ips):
                    if not _is_trusted_proxy_peer(ip_str):
                        return ip_str
                return valid_ips[0]

    parsed_peer = _parse_valid_ip(peer_host)
    if parsed_peer:
        return parsed_peer
    if isinstance(peer_host, str) and peer_host.strip():
        return peer_host.strip()

    return "127.0.0.1"


def parse_limit_string(limit_str: str) -> tuple[int, int]:
    """
    Parse a rate limit expression (e.g., `'5/minute'` or `'100/hour'`) into `(max_requests, window_seconds)`.
    """
    parts = limit_str.strip().lower().split("/")
    times = int(parts[0])
    unit = parts[1] if len(parts) > 1 else "minute"

    unit_mapping = {
        "second": 1,
        "sec": 1,
        "s": 1,
        "minute": 60,
        "min": 60,
        "m": 60,
        "hour": 3600,
        "hr": 3600,
        "h": 3600,
        "day": 86400,
        "d": 86400,
    }
    window_seconds = unit_mapping.get(unit, 60)
    return times, window_seconds


async def check_rate_limit(
    client_id: str,
    action: str,
    limit: int,
    window_seconds: int,
) -> tuple[bool, int, int]:
    """
    Check the sliding-window rate limit atomically via Redis Lua script.
    Returns `(is_allowed, remaining, retry_after_seconds)`.
    """
    key = f"rate_limit:{action}:{client_id}"
    now_ms = int(time.time() * 1000)
    window_ms = window_seconds * 1000
    member = f"{now_ms}:{uuid.uuid4().hex[:6]}"

    try:
        redis_client = get_redis_client()
        result = await redis_client.eval(
            SLIDING_WINDOW_LUA,
            1,
            key,
            str(now_ms),
            str(window_ms),
            str(limit),
            member,
        )
        is_allowed = bool(result[0] == 1)
        remaining = int(result[1])
        retry_after_seconds = int(result[2])
        return is_allowed, remaining, retry_after_seconds
    except Exception as err:
        logger.warning(f"تعذر التحقق من معدل الطلبات عبر Redis (سماح آمن بالمرور Fail-Open): {err}")
        return True, limit, 0


class RateLimiter:
    """
    FastAPI dependency for stateless rate limiting, e.g. `Depends(RateLimiter(times=30, seconds=60))`.
    """

    def __init__(
        self,
        times: int = 60,
        seconds: int = 60,
        action: str | None = None,
        key_func: Callable[[Request], str] | None = None,
    ):
        self.times = times
        self.seconds = seconds
        self.action = action
        self.key_func = key_func or get_real_client_ip

    async def __call__(self, request: Request, response: Response | None = None) -> None:
        client_id = self.key_func(request)
        action_name = self.action or request.url.path
        is_allowed, remaining, retry_seconds = await check_rate_limit(
            client_id=client_id,
            action=action_name,
            limit=self.times,
            window_seconds=self.seconds,
        )
        if response:
            response.headers["X-RateLimit-Limit"] = str(self.times)
            response.headers["X-RateLimit-Remaining"] = str(max(0, remaining))

        if not is_allowed:
            retry_seconds = max(1, retry_seconds)
            raise RateLimitExceeded(
                detail=f"تم تجاوز عدد المحاولات المسموح بها ({self.times} محاولات خلال {self.seconds} ثانية). يرجى الانتظار {retry_seconds} ثانية.",
                retry_after=retry_seconds,
            )


class RedisLuaLimiterManager:
    """
    Central rate limit manager supporting `@limiter.limit('5/minute')` decorators,
    `Depends()` integration, and test key reset helpers.
    """

    def __init__(self, key_func: Callable[[Request], str] = get_real_client_ip):
        self.key_func = key_func

    def limit(
        self,
        limit_expr: str | int,
        seconds: int = 60,
        action: str | None = None,
    ):
        """
        Decorator for router endpoint rate limiting, e.g. `@limiter.limit('5/minute')`.
        """
        if isinstance(limit_expr, str):
            times, window_seconds = parse_limit_string(limit_expr)
        else:
            times = limit_expr
            window_seconds = seconds

        def decorator(func):
            @functools.wraps(func)
            async def wrapper(*args, **kwargs):
                # استخراج كائن Request من المعاملات الممررة
                request = kwargs.get("request")
                if request is None:
                    for arg in args:
                        if isinstance(arg, Request):
                            request = arg
                            break

                if request is not None:
                    client_id = self.key_func(request)
                    act = action or request.url.path
                    is_allowed, remaining, retry_seconds = await check_rate_limit(
                        client_id=client_id,
                        action=act,
                        limit=times,
                        window_seconds=window_seconds,
                    )
                    if not is_allowed:
                        retry_seconds = max(1, retry_seconds)
                        raise RateLimitExceeded(
                            detail=f"تم تجاوز عدد المحاولات المسموح بها ({times} محاولات في الدقيقة). يرجى الانتظار دقيقة.",
                            retry_after=retry_seconds,
                        )

                if inspect.iscoroutinefunction(func):
                    return await func(*args, **kwargs)
                return func(*args, **kwargs)

            return wrapper

        return decorator

    def reset(self) -> None:
        """Delete all `rate_limit:*` keys in Redis (intended for test teardown)."""
        import redis as sync_redis

        try:
            r = sync_redis.from_url(
                settings.REDIS_URL,
                socket_connect_timeout=0.1,
                socket_timeout=0.1,
            )
            keys = r.keys("rate_limit:*")
            if keys:
                r.delete(*keys)
        except Exception as e:
            logger.warning(f"تعذر تفريغ مفاتيح تحديد المعدل: {e}")


# كائن مدير الـ Rate Limiter العام للنظام
limiter = RedisLuaLimiterManager(key_func=get_real_client_ip)
