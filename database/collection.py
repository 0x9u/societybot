from typing import Generic, TypeVar, Optional
from bson import ObjectId
from motor.motor_asyncio import (
    AsyncIOMotorCollection,
)
from pydantic import BaseModel

T = TypeVar("T", bound=BaseModel)

class Collection(Generic[T]):
    def __init__(self, col: AsyncIOMotorCollection, model: type[T]):
        self._col = col
        self._model = model

    async def insert(self, obj: T) -> ObjectId:
        res = await self._col.insert_one(obj.model_dump(by_alias=True))
        return res.inserted_id

    async def get_all(self) -> list[T]:
        docs = await self._col.find().to_list(length=None)
        return [self._model.model_validate(doc) for doc in docs]
    
    async def get_by_id(self, oid: ObjectId) -> Optional[T]:
        doc = await self._col.find_one({"_id": oid})
        return self._model.model_validate(doc) if doc else None

    # TODO: split into PUT and PATCH, this lowk a combination of both
    async def update_by_id(self, oid: ObjectId, patch: T, upsert: bool = False) -> bool:
        res = await self._col.update_one({"_id": oid}, {"$set": patch.model_dump(by_alias=True, exclude_none=True)}, upsert=upsert)
        return res.modified_count > 0 or res.upserted_id is not None

    async def delete_by_id(self, oid: ObjectId) -> bool:
        res = await self._col.delete_one({"_id": oid})
        return res.deleted_count > 0
