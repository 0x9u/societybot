from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from .collection import Collection


class AntiNukeConfig(BaseModel):
    model_config = ConfigDict(from_attributes=True, extra="forbid", populate_by_name=True)

    # guild id
    id: int = Field(alias="_id")
    enabled: bool = False
    log_channel_id: int | None = None
    punishment: Literal["quarantine", "kick", "ban"] = "quarantine"
    # trusted besides the owner, never punished
    whitelist: list[int] = Field(default_factory=list)
    # action -> allowed per window, overrides the defaults
    limits: dict[str, int] = Field(default_factory=dict)
    window: int = 30
    min_account_age_days: int = 0
    block_bots: bool = True
    quarantine_role_id: int | None = None
    # user id -> role ids taken off them, given back on release
    quarantined: dict[str, list[int]] = Field(default_factory=dict)
    # channels lockdown changed, so unlock only touches those
    locked_channels: list[int] = Field(default_factory=list)


class AntiNukeDatabase(Collection[AntiNukeConfig]):
    async def set_fields(self, oid: int, fields: dict[str, Any]):
        await self.upsert_fields(oid, fields)

    async def unset(self, oid: int, path: str):
        await self._col.update_one({"_id": oid}, {"$unset": {path: ""}})

    async def toggle_whitelist(self, oid: int, user_id: int, add: bool):
        await self.upsert_fields(oid, {"whitelist": user_id}, "$addToSet" if add else "$pull")
