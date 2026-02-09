from enum import Enum
from pydantic import BaseModel, Field, ConfigDict
import pymongo
from .collection import Collection

class CooldownType(str, Enum):
    SHORT = "short"
    MEDIUM = "medium"
    LONG = "long"

class User(BaseModel):
    model_config = ConfigDict(extra="forbid", validate_assignment=True, populate_by_name=True)
    
    id: int = Field(default=0, alias="_id")
    word_count: int = 0
    cooldown_type : CooldownType = CooldownType.LONG
    
    level: int = 0
    current_xp: int = 0
    xp_to_next_level: int = 0

    wallet: int = 0
    bank: int = 0

    femboys: int = 0
    farms: int = 0
    factories: int = 0


class UserDatabase(Collection[User]):
    async def get_by_id(self, user_id: int) -> User:
        user = await super().get_by_id(user_id)
        if user:
            return user
        
        # create user if not exist
        user = User(id=user_id)
        await self._col.insert_one(user.model_dump(by_alias=True))
        return user
    
    async def sort_by_word_count(self, limit: int = 10) -> list[User]:
        return map(User.model_validate, await self._col.find().limit(limit).sort("word_count", pymongo.DESCENDING).to_list())

    async def sort_by_wallet(self, limit: int = 10) -> list[User]:
        return map(User.model_validate, await self._col.find().limit(limit).sort("wallet", pymongo.DESCENDING).to_list())

    async def sort_by_bank(self, limit: int = 10) -> list[User]:
        return map(User.model_validate, await self._col.find().limit(limit).sort("bank", pymongo.DESCENDING).to_list())
