from enum import Enum
from pydantic import BaseModel, Field, ConfigDict, model_validator, ValidationInfo, PrivateAttr
from typing import Any
import pymongo
from pymongo.errors import DuplicateKeyError
from motor.motor_asyncio import AsyncIOMotorCollection
from .collection import Collection

# written as $inc deltas so concurrent commands don't overwrite each other
COUNTERS = {"wallet", "bank", "bank_limit", "word_count"}
DICT_COUNTERS = {"inventory", "tycoon"}
# can't go below zero, so a check-then-spend can't be raced into spending twice
GUARDED = {"wallet", "bank", "inventory", "tycoon"}
# written one entry at a time, so two commands touching different entries can't undo each other
# dicts written per key, so other keys and $inc'd fields (pet wins) in them aren't overwritten
KEYED = {"farm", "tycoon_next_collect", "cooldowns", "pet"}
STALE_GUARDED = {"level", "prestige"}

class CooldownType(str, Enum):
    short = "short"
    medium = "medium"
    long = "long"

class Pet(BaseModel):
    model_config = ConfigDict(extra="forbid")
    type : str
    name : str
    fed_at : int # unix time
    wins : int = 0
    losses : int = 0

LEVEL_REWARD_COINS = 50  # times the new level


class User(BaseModel):
    model_config = ConfigDict(extra="forbid", validate_assignment=True, populate_by_name=True)
    
    id: int = Field(default=0, alias="_id")
    word_count: int = 0
    cooldown_type : CooldownType = CooldownType.long
    
    level: int = 0
    current_xp: int = 0
    xp_to_next_level: int = 20

    wallet: int = 0
    bank: int = 0
    bank_limit : int = 0

    tycoon : dict[str, int] = Field(default_factory=dict)
    tycoon_next_collect : dict[str, int] = Field(default_factory=dict) # id to timestamp
    
    inventory : dict[str, int] = Field(default_factory=dict)

    gatcha_wiki : list[int] = Field(default_factory=list) # gatch wiki ids

    # command name -> unix time it can next be used, only written by claim_cooldown
    cooldowns : dict[str, int] = Field(default_factory=dict)
    daily_streak : int = 0

    # items kept from ai adventures, just for show
    relics : list[str] = Field(default_factory=list)

    # plot index -> {"crop", "ready_at", "watered"}, empty plots are missing
    farm : dict[str, dict[str, Any]] = Field(default_factory=dict)
    plots : int = 3

    job : str | None = None
    prestige : int = 0
    pet : Pet | None = None

    # LOCAL DATA
    
    # is user currently heisting another?
    heisting : bool = Field(default=False, exclude=True)
    
    # who is heisting the user?
    heist_offenders : list[int] = Field(default_factory=list, exclude=True)

    # what was loaded from the db, updates only write the difference
    _snapshot: dict[str, Any] | None = PrivateAttr(default=None)

    @model_validator(mode="after")
    def add_local_data(self, info : ValidationInfo) -> 'User':
        if info.context:
            if "heisting" in info.context:
                self.heisting = info.context["heisting"]
            
            if "heist_offenders" in info.context:
                self.heist_offenders = info.context["heist_offenders"]

        return self

    def add_xp(self, xp: int) -> int:
        """Pays each new level's reward and returns how many levels were gained."""
        self.current_xp += xp
        gained = 0
        while self.current_xp >= self.xp_to_next_level:
            self.current_xp -= self.xp_to_next_level
            self.xp_to_next_level *= 2
            self.level += 1
            self.wallet += LEVEL_REWARD_COINS * self.level
            gained += 1
        return gained


class UserDatabase(Collection[User]):
    async def get_by_id(self, oid: int) -> User:
        user = await super().get_by_id(oid)
        if not user:
            # create user if not exist
            user = User.model_validate(User(_id=oid))
            try:
                await self._col.insert_one(user.model_dump(by_alias=True))
            except DuplicateKeyError:
                # two first touches at once, the other one won
                user = await super().get_by_id(oid)
                assert user is not None
        user._snapshot = user.model_dump(by_alias=True)
        return user

    async def update_by_id(self, oid: int, update: User, upsert: bool = False, guard: bool = True,
                           expect: dict[str, Any] | None = None) -> bool:
        # expect: extra conditions the stored user must still meet, e.g. a plot nobody else harvested
        # False (nothing written) if a guarded balance would go below zero,
        # guard=False lets it go negative (the house paying out)
        if update._snapshot is None:
            return await super().update_by_id(oid, update, upsert)

        old, new = update._snapshot, update.model_dump(by_alias=True)
        query: dict[str, Any] = {"_id": oid, **(expect or {})}
        inc: dict[str, int] = {}
        set_stage: dict[str, Any] = {}
        unset_stage: dict[str, str] = {}

        for key, value in new.items():
            before = old[key]
            if value == before:
                continue
            if key in COUNTERS:
                inc[key] = value - before
                if guard and key in GUARDED and value < before:
                    query[key] = {"$gte": before - value}
            elif key in DICT_COUNTERS:
                for k in value.keys() | before.keys():
                    a, b = before.get(k, 0), value.get(k)
                    if b is None:
                        # removed when used up, only if nobody else changed it meanwhile
                        unset_stage[f"{key}.{k}"] = ""
                        query[f"{key}.{k}"] = a
                    elif a != b:
                        inc[f"{key}.{k}"] = b - a
                        if guard and key in GUARDED and b < a:
                            query[f"{key}.{k}"] = {"$gte": a - b}
            elif key in KEYED and isinstance(value, dict) and isinstance(before, dict):
                for k in value.keys() | before.keys():
                    if k in value and value[k] == before.get(k):
                        continue
                    if k not in value:
                        unset_stage[f"{key}.{k}"] = ""
                    else:
                        set_stage[f"{key}.{k}"] = value[k]
                    # only if nobody changed it since the read, e.g. a plot harvested while it was being watered
                    query[f"{key}.{k}"] = before[k] if k in before else {"$exists": False}
            else:
                set_stage[key] = value
                if key in STALE_GUARDED:  # a stale write must not undo a level up or prestige
                    query[key] = before

        stages = {"$inc": inc, "$set": set_stage, "$unset": unset_stage}
        stages = {op: fields for op, fields in stages.items() if fields}
        if not stages:
            return True

        res = await self._col.update_one(query, stages)
        if res.matched_count == 0:
            return False
        update._snapshot = new
        return True
    
    async def record_fight(self, winner_id: int, loser_id: int):
        # $inc, so a feed or rename during the fight isn't overwritten
        await self._col.update_one({"_id": winner_id, "pet": {"$ne": None}}, {"$inc": {"pet.wins": 1}})
        await self._col.update_one({"_id": loser_id, "pet": {"$ne": None}}, {"$inc": {"pet.losses": 1}})

    async def claim_cooldown(self, user_id: int, key: str, seconds: int, now: int) -> int | None:
        # previous ready time (0 if never used), None if still cooling down
        path = f"cooldowns.{key}"
        doc = await self._col.find_one_and_update(
            {"_id": user_id, "$or": [{path: {"$lte": now}}, {path: {"$exists": False}}]},
            {"$set": {path: now + seconds}},
            projection={"cooldowns": 1})
        if doc is None:
            return None
        return doc.get("cooldowns", {}).get(key, 0)

    async def insert_gatcha_wiki_cards(self, user_id: int, gatcha_wiki_ids: list[int]) -> bool:

        res = await self._col.update_one(
            {"_id": user_id},
            {
                "$addToSet": {
                "gatcha_wiki": {"$each": gatcha_wiki_ids}
                }
            },
            upsert=True
        )

        return res.modified_count > 0 or res.upserted_id is not None
    
    async def sort_by_word_count(self, limit: int = 10) -> list[User]:
        return [User.model_validate(doc) for doc in await self._col.find().limit(limit).sort("word_count", pymongo.DESCENDING).to_list()]


class LotteryDatabase:
    # one shared round, {"_id": "current", "pot": int, "tickets": {user id: count}}
    def __init__(self, col: AsyncIOMotorCollection):
        self._col = col

    async def buy(self, user_id: int, tickets: int, cost: int):
        await self._col.update_one({"_id": "current"},
                                   {"$inc": {"pot": cost, f"tickets.{user_id}": tickets}}, upsert=True)

    async def current(self) -> dict[str, Any]:
        return await self._col.find_one({"_id": "current"}) or {"pot": 0, "tickets": {}}

    async def take_round(self) -> dict[str, Any] | None:
        # removing it starts the next round, so a ticket is never in two draws
        return await self._col.find_one_and_delete({"_id": "current"})


class PokerEscrowDatabase:
    # chips at each poker table, {"_id": channel id, "stacks": {user id: chips}}, refunded if the bot restarts
    def __init__(self, col: AsyncIOMotorCollection):
        self._col = col

    async def save(self, channel_id: int, stacks: dict[int, int]):
        await self._col.update_one({"_id": channel_id},
                                   {"$set": {"stacks": {str(k): v for k, v in stacks.items()}}}, upsert=True)

    async def delete(self, channel_id: int):
        await self._col.delete_one({"_id": channel_id})

    async def take_all(self) -> list[dict[str, Any]]:
        docs = await self._col.find().to_list(length=None)
        await self._col.delete_many({"_id": {"$in": [d["_id"] for d in docs]}})
        return docs

