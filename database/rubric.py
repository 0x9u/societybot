from pydantic import BaseModel, Field, ConfigDict, field_validator, field_serializer
from .collection import Collection
from .verify import decrypt_field, encrypt_field

from typing import Any, ClassVar
from redis.asyncio import Redis
from redis.exceptions import ConnectionError as RedisConnectionError
import logging
from datetime import datetime, timezone

class RubricConfig(BaseModel):
    model_config = ConfigDict(from_attributes=True,
                              extra="forbid", populate_by_name=True)

    # guild id
    id: int = Field(alias="_id")
    session_id: str
    society_id: str = ""

    title: str = ""
    content: str = ""
    color: int = 0

    channel_id: int = 0
    message_id: int = 0
    cron_time: str = "0 12 * * *"

    @field_validator("session_id", mode="before")
    @classmethod
    def decrypt_session_id(cls, v: Any) -> Any:
        return decrypt_field(v)

    @field_serializer("session_id")
    def encrypt_session_id(self, v: str) -> str:
        return encrypt_field(v)

class RubricDatabase(Collection[RubricConfig]):
    async def remove_legacy_email(self):
        await self._col.update_many({"email": {"$exists": True}}, {"$unset": {"email": ""}})


class CachedMembership(BaseModel):
    model_config = ConfigDict(extra="forbid")

    membership_id: str
    full_name: str
    email: str
    phone_number: str = ""

    @field_validator("membership_id", "full_name", "email", "phone_number", mode="before")
    @classmethod
    def decrypt(cls, v: Any) -> Any:
        return decrypt_field(v)

    @field_serializer("membership_id", "full_name", "email", "phone_number")
    def encrypt(self, v: str) -> str:
        return encrypt_field(v)

class MembershipCache(BaseModel):
    model_config = ConfigDict(from_attributes=True, extra="forbid", populate_by_name=True)

    # guild id
    id: int = Field(alias="_id")
    fetched_at: datetime
    memberships: list[CachedMembership] = Field(default_factory=list)

    @property
    def age_seconds(self) -> float:
        fetched = self.fetched_at if self.fetched_at.tzinfo else self.fetched_at.replace(tzinfo=timezone.utc)
        return (datetime.now(timezone.utc) - fetched).total_seconds()


class MembershipRedisCache:
    # stale lists are still used when rubric is down, so keep them well past the 24h refresh
    TTL_SECONDS: ClassVar[int] = 7 * 24 * 60 * 60

    # redis None (REDIS_URL=none) or unreachable disables caching: every lookup goes to rubric
    def __init__(self, redis: Redis | None):
        self._redis: Redis | None = redis

    @staticmethod
    def _key(guild_id: int) -> str:
        return f"membership_cache:{guild_id}"

    async def get_by_id(self, guild_id: int) -> MembershipCache | None:
        if self._redis is None:
            return None
        try:
            raw: bytes | str | None = await self._redis.get(self._key(guild_id))
        except RedisConnectionError as e:
            logging.warning("membership cache unavailable: %s", e)
            return None
        return MembershipCache.model_validate_json(raw) if raw else None

    async def update_by_id(self, guild_id: int, cache: MembershipCache, upsert: bool = True) -> None:
        if self._redis is None:
            return
        try:
            await self._redis.set(self._key(guild_id), cache.model_dump_json(by_alias=True), ex=self.TTL_SECONDS)
        except RedisConnectionError as e:
            logging.warning("membership cache unavailable: %s", e)

    async def delete_by_id(self, guild_id: int) -> None:
        if self._redis is None:
            return
        try:
            await self._redis.delete(self._key(guild_id))
        except RedisConnectionError as e:
            logging.warning("membership cache unavailable: %s", e)
