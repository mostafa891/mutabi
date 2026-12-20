import asyncio
import logging

import redis.asyncio as aioredis

from nexuscrm.core.config import settings

logger = logging.getLogger(__name__)

_redis_clients: dict[asyncio.AbstractEventLoop, aioredis.Redis] = {}


def get_redis_client() -> aioredis.Redis:
    """
    Return an async Redis client bound to the currently running event loop.
    Keys clients by the loop object (not `id()`) and prunes closed loops (e.g. from E2E worker threads)
    automatically to prevent stale loop errors.
    """
    current_loop = asyncio.get_running_loop()

    # تنظيف عملاء الحلقات المغلقة لتفادي إعادة استخدام عميل مربوط بحلقة ميتة
    for loop in list(_redis_clients):
        if loop.is_closed():
            _redis_clients.pop(loop, None)

    client = _redis_clients.get(current_loop)
    if client is None:
        client = aioredis.from_url(
            settings.REDIS_URL,
            decode_responses=True,
            socket_timeout=5.0,
            socket_connect_timeout=5.0,
        )
        _redis_clients[current_loop] = client
    return client


class TokenStore:
    """
    Manage refresh token JTIs in Redis for validation, token rotation, and immediate session revocation.
    """

    @staticmethod
    def _key(user_id: int | str, jti: str) -> str:
        return f"refresh_token:{user_id}:{jti}"

    @classmethod
    async def store_refresh_token(
        cls, user_id: int | str, jti: str, ttl_seconds: int | None = None
    ) -> bool:
        """Store a refresh token JTI in Redis with an expiration TTL."""
        if ttl_seconds is None:
            ttl_seconds = settings.REFRESH_TOKEN_EXPIRE_DAYS * 86400

        try:
            client = get_redis_client()
            key = cls._key(user_id, jti)
            await client.set(key, "active", ex=ttl_seconds)
            return True
        except Exception as err:
            logger.warning(f"تعذر حفظ رمز التجديد في Redis: {err}")
            return False

    @classmethod
    async def is_refresh_token_valid(cls, user_id: int | str, jti: str) -> bool:
        """Check whether a refresh token JTI exists in Redis (fail-closed on Redis errors)."""
        try:
            client = get_redis_client()
            key = cls._key(user_id, jti)
            exists = await client.exists(key)
            return bool(exists)
        except Exception as err:
            logger.error(f"تعذر التحقق من رمز التجديد في Redis (Fail-Closed): {err}")
            # نمط Fail-Closed الأمني: رفض أي رمز تجديد عند تعذر التحقق لمنع قبول الرموز الملغاة
            return False

    @classmethod
    async def revoke_refresh_token(cls, user_id: int | str, jti: str) -> bool:
        """Revoke a single refresh token JTI immediately from Redis."""
        try:
            client = get_redis_client()
            key = cls._key(user_id, jti)
            await client.delete(key)
            return True
        except Exception as err:
            logger.warning(f"تعذر إبطال رمز التجديد في Redis: {err}")
            return False

    @classmethod
    async def revoke_all_user_tokens(cls, user_id: int | str) -> bool:
        """Revoke all active refresh token sessions for a user in Redis."""
        try:
            client = get_redis_client()
            pattern = f"refresh_token:{user_id}:*"
            keys = []
            async for k in client.scan_iter(match=pattern):
                keys.append(k)
            if keys:
                await client.delete(*keys)
            return True
        except Exception as err:
            logger.warning(f"تعذر إبطال جميع رموز المستخدم في Redis: {err}")
            return False

    @classmethod
    async def revoke_other_user_tokens(cls, user_id: int | str, current_jti: str) -> bool:
        """Revoke all refresh token sessions for a user except `current_jti`."""
        try:
            client = get_redis_client()
            pattern = f"refresh_token:{user_id}:*"
            current_key = cls._key(user_id, current_jti)
            keys_to_delete = []
            async for k in client.scan_iter(match=pattern):
                if k != current_key:
                    keys_to_delete.append(k)
            if keys_to_delete:
                await client.delete(*keys_to_delete)
            return True
        except Exception as err:
            logger.warning(f"تعذر إبطال الجلسات الأخرى في Redis: {err}")
            return False


token_store = TokenStore()
