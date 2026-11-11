from pydantic import BaseModel, Field, ConfigDict
from .cache import RedisCache
from .collection import Collection
from .verify import Encrypted

import asyncio
from typing import ClassVar
from datetime import datetime, timezone

class RubricConfig(BaseModel):
    model_config = ConfigDict(from_attributes=True,
                              extra="forbid", populate_by_name=True)

    # guild id
    id: int = Field(alias="_id")
    session_id: Encrypted[str]
    society_id: str = ""

    title: str = ""
    content: str = ""
    color: int = 0

    channel_id: int = 0
    message_id: int = 0
    cron_time: str = "0 12 * * *"

class RubricDatabase(Collection[RubricConfig]):
    async def remove_legacy_email(self):
        await self._col.update_many({"email": {"$exists": True}}, {"$unset": {"email": ""}})


class CachedMembership(BaseModel):
    model_config = ConfigDict(extra="forbid")

    membership_id: Encrypted[str]
    full_name: Encrypted[str]
    email: Encrypted[str]
    phone_number: Encrypted[str] = ""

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


class MembershipRedisCache(RedisCache):
    # stale lists are still used when rubric is down, so keep them well past the 24h refresh
    TTL_SECONDS: ClassVar[int] = 7 * 24 * 60 * 60
    PREFIX: ClassVar[str] = "membership_cache:"

    @staticmethod
    def _key(guild_id: int) -> str:
        return str(guild_id)

    async def get_by_id(self, guild_id: int) -> MembershipCache | None:
        raw = await self.get(self._key(guild_id))
        # every member is decrypted (or encrypted below), in a thread so the bot keeps answering meanwhile
        return await asyncio.to_thread(MembershipCache.model_validate, raw) if raw else None

    async def update_by_id(self, guild_id: int, cache: MembershipCache, upsert: bool = True) -> None:
        data = await asyncio.to_thread(cache.model_dump, mode="json", by_alias=True)
        await self.set(self._key(guild_id), data, self.TTL_SECONDS)

    async def delete_by_id(self, guild_id: int) -> None:
        await self.delete(self._key(guild_id))
