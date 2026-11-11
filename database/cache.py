import json
import logging
from typing import Any

from redis.asyncio import Redis
from redis.exceptions import RedisError


class RedisCache:
    """JSON values kept in redis, so they survive restarts and are shared between processes.
    Redis None (REDIS_URL=none) or unreachable makes every read a miss and every write a no-op."""

    def __init__(self, redis: Redis | None):
        self._redis: Redis | None = redis

    async def get(self, key: str) -> Any | None:
        if self._redis is None:
            return None
        try:
            raw = await self._redis.get(key)
        except RedisError as e:
            logging.warning("redis cache unavailable: %s", e)
            return None
        return json.loads(raw) if raw else None

    async def delete(self, key: str) -> None:
        if self._redis is None:
            return
        try:
            await self._redis.delete(key)
        except RedisError as e:
            logging.warning("redis cache unavailable: %s", e)

    async def set(self, key: str, value: Any, ttl: int) -> None:
        if self._redis is None:
            return
        try:
            await self._redis.set(key, json.dumps(value), ex=ttl)
        except RedisError as e:
            logging.warning("redis cache unavailable: %s", e)
