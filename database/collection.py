from bson import ObjectId
from motor.motor_asyncio import (
    AsyncIOMotorClient,
    AsyncIOMotorCollection,
)
from pydantic import BaseModel

class Collection[T : BaseModel]:
    def __init__(self, client: AsyncIOMotorClient, col: AsyncIOMotorCollection, model: type[T]):
        self._client = client
        self._col = col
        self._model = model

    async def insert(self, obj: T) -> ObjectId:
        res = await self._col.insert_one(obj.model_dump(by_alias=True))
        return res.inserted_id

    async def get_all(self) -> list[T]:
        docs = await self._col.find().to_list(length=None)
        return [self._model.model_validate(doc) for doc in docs]
    
    async def get_by_id(self, oid: ObjectId) -> T | None:
        doc = await self._col.find_one({"_id": oid})
        return self._model.model_validate(doc) if doc else None

    # WARNING: Any updates to do with a collection, e.g. dict | list, must have a dedicated method 
    # otherwise data may be loss from concurrent writes
    async def update_by_id(self, oid: ObjectId, update: T, upsert: bool = False) -> bool:
        res = await self._col.update_one({"_id": oid},
            {"$set": update.model_dump(by_alias=True)}, upsert=upsert)
        return res.modified_count > 0 or res.upserted_id is not None

    async def patch_by_id(self, oid: ObjectId, patch: T) -> bool:
        res = await self._col.update_one({"_id": oid},
            {"$set": patch.model_dump(by_alias=True, exclude_unset=True)})
        return res.modified_count > 0
    
    async def delete_by_id(self, oid: ObjectId) -> bool:
        res = await self._col.delete_one({"_id": oid})
        return res.deleted_count > 0
