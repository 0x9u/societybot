from enum import Enum
from pydantic import BaseModel, Field, ConfigDict, model_validator, ValidationInfo
import pymongo
from .collection import Collection

class CooldownType(str, Enum):
    short = "short"
    medium = "medium"
    long = "long"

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
    
    # LOCAL DATA
    
    # is user currently heisting another?
    heisting : bool = Field(default=False, exclude=True)
    
    # who is heisting the user?
    heist_offenders : list[int] = Field(default_factory=list, exclude=True)
    
    @model_validator(mode="after")
    def add_local_data(self, info : ValidationInfo) -> 'User':
        if info.context:
            if "heisting" in info.context:
                self.heisting = info.context["heisting"]
            
            if "heist_offenders" in info.context:
                self.heist_offenders = info.context["heist_offenders"]

        return self

    def add_xp(self, xp: int):
        self.current_xp += xp
        if self.current_xp >= self.xp_to_next_level:
            self.level += 1
            self.current_xp = self.current_xp - self.xp_to_next_level
            self.xp_to_next_level = self.xp_to_next_level * 2


class UserDatabase(Collection[User]):
    async def get_by_id(self, user_id: int) -> User:
        user = await super().get_by_id(user_id)
        if user:
            return user
        
        # create user if not exist
        user = User.model_validate(User(_id=user_id))
        await self._col.insert_one(user.model_dump(by_alias=True))
        return user
    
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

    async def sort_by_wallet(self, limit: int = 10) -> list[User]:
        return [User.model_validate(doc) for doc in await self._col.find().limit(limit).sort("wallet", pymongo.DESCENDING).to_list()]

    async def sort_by_bank(self, limit: int = 10) -> list[User]:
        return [User.model_validate(doc) for doc in await self._col.find().limit(limit).sort("bank", pymongo.DESCENDING).to_list()]

