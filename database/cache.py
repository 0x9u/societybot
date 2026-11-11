import json
import logging
from typing import Any, Awaitable, Callable, ClassVar

from redis.asyncio import Redis
from redis.exceptions import RedisError


async def delete_matching(redis: Redis | None, pattern: str) -> int:
    # scan, not KEYS, so a big redis isn't blocked while it looks
    if redis is None:
        return 0
    keys = [key async for key in redis.scan_iter(match=pattern)]
    return await redis.delete(*keys) if keys else 0


class RedisCache:
    """JSON values kept in redis, so they survive restarts and are shared between processes.
    Redis None (REDIS_URL=none) or unreachable makes every read a miss and every write a no-op.
    Stored as plain json, so never put personal data here (the membership cache encrypts its own)."""

    PREFIX: ClassVar[str] = "api:"  # so clear() only removes these, not other things kept in the same redis

    def __init__(self, redis: Redis | None):
        self._redis: Redis | None = redis

    async def get(self, key: str) -> Any | None:
        if self._redis is None:
            return None
        try:
            raw = await self._redis.get(self.PREFIX + key)
            return json.loads(raw) if raw else None
        except (RedisError, ValueError) as e:  # ValueError: a value that isn't json
            logging.warning("redis cache unavailable: %s", e)
            return None

    async def delete(self, key: str) -> None:
        if self._redis is None:
            return
        try:
            await self._redis.delete(self.PREFIX + key)
        except RedisError as e:
            logging.warning("redis cache unavailable: %s", e)

    async def set(self, key: str, value: Any, ttl: int) -> None:
        if self._redis is None:
            return
        try:
            await self._redis.set(self.PREFIX + key, json.dumps(value), ex=ttl)
        except RedisError as e:
            logging.warning("redis cache unavailable: %s", e)

    async def json(self, key: str, ttl: int, fetch: Callable[[], Awaitable[Any]]) -> Any:
        # None isn't cached, so a miss or an outage is asked again next time
        if (value := await self.get(key)) is not None:
            return value
        if (value := await fetch()) is not None:
            await self.set(key, value, ttl)
        return value

    async def clear(self) -> int:
        """Removes every saved value, returns how many. Raises RedisError if redis is unreachable."""
        return await delete_matching(self._redis, f"{self.PREFIX}*")
