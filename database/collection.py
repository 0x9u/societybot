from motor.motor_asyncio import (
    AsyncIOMotorClient,
    AsyncIOMotorCollection,
)
from datetime import date, datetime
from typing import Annotated, Any

from pydantic import BaseModel, BeforeValidator, PlainSerializer

# mongo can't store bare dates
MongoDate = Annotated[date, BeforeValidator(lambda v: v.date() if isinstance(v, datetime) else v),
                      PlainSerializer(lambda d: datetime.combine(d, datetime.min.time()))]

class Collection[T : BaseModel, I = int]:
    def __init__(self, client: AsyncIOMotorClient, col: AsyncIOMotorCollection, model: type[T]):
        self._client = client
        self._col = col
        self._model = model

    async def insert(self, obj: T) -> I:
        res = await self._col.insert_one(obj.model_dump(by_alias=True))
        return res.inserted_id

    async def get_all(self) -> list[T]:
        docs = await self._col.find().to_list(length=None)
        return [self._model.model_validate(doc) for doc in docs]
    
    async def get_by_id(self, oid: I) -> T | None:
        doc = await self._col.find_one({"_id": oid})
        return self._model.model_validate(doc) if doc else None

    async def get_or_default(self, oid: I) -> T:
        return await self.get_by_id(oid) or self._model(_id=oid)

    async def upsert_fields(self, oid: I, fields: dict[str, Any], op: str = "$set"):
        # a new document gets the model defaults, minus the fields being written (mongo refuses both)
        await self._col.update_one(
            {"_id": oid},
            {op: fields,
             "$setOnInsert": self._model(_id=oid).model_dump(by_alias=True, exclude={f.split(".")[0] for f in fields} | {"id"})},
            upsert=True)

    # WARNING: Any updates to do with a collection, e.g. dict | list, must have a dedicated method 
    # otherwise data may be loss from concurrent writes
    async def update_by_id(self, oid: I, update: T, upsert: bool = False) -> bool:
        res = await self._col.update_one({"_id": oid},
            {"$set": update.model_dump(by_alias=True)}, upsert=upsert)
        return res.modified_count > 0 or res.upserted_id is not None

    async def delete_by_id(self, oid: I) -> bool:
        res = await self._col.delete_one({"_id": oid})
        return res.deleted_count > 0
