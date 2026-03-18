from pydantic import BaseModel, Field, ConfigDict
from .collection import Collection
from bson import ObjectId

class RoleMentionConfig(BaseModel):
    model_config = ConfigDict(from_attributes=True,
                              extra="forbid", populate_by_name=True)

    # guild id
    id: int = Field(alias="_id")
    
    roles : dict[int, list[int]] = {} # (role to be pinged) -> (roles)

class RoleMentionDatabase(Collection[RoleMentionConfig]):
    
    async def get_allowed_ids_by_role_id(self, oid: ObjectId, role_id: int) -> list[int]:
        doc = await self._col.find_one({"_id": oid}, {f"roles.{role_id}": 1})
        if doc and "roles" in doc and str(role_id) in doc["roles"]:
            return doc["roles"][str(role_id)]
        return []

    async def add_permitted_id(self, oid: ObjectId, role_id: int, target_id: int) -> bool:
        res = await self._col.update_one(
        {"_id": oid},
        {
            "$addToSet": {f"roles.{role_id}": target_id},
            "$setOnInsert": RoleMentionConfig(id=oid).model_dump(by_alias=True, exclude={"roles"})
        },
        upsert=True
    )
        return res.modified_count > 0

    async def remove_permitted_id(self, oid: ObjectId, role_id: int, target_id: int) -> bool:
        res = await self._col.update_one(
            {"_id": oid},
            {"$pull": {f"roles.{role_id}": target_id}}
        )

        modified = res.modified_count > 0

        if modified:
            # removes roles array if empty
            await self._col.update_one(
                {"_id": oid, f"roles.{role_id}": {"$size": 0}},
                {"$unset": {f"roles.{role_id}": ""}}
            )
    
        return modified

    async def delete_role_config(self, oid: ObjectId, role_id: int) -> bool:
        res = await self._col.update_one(
            {"_id": oid},
            {"$unset": {f"roles.{role_id}": ""}}
        )
        return res.modified_count > 0