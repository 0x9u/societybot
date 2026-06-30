from pydantic import BaseModel, Field, ConfigDict
from bson import ObjectId

from typing import Dict, List

from .collection import Collection

class RoleMentionConfig(BaseModel):
    model_config = ConfigDict(from_attributes=True,
                              extra="forbid", populate_by_name=True)

    # guild id
    id: int = Field(alias="_id")
    
    roles : Dict[str, List[int]] = {} # (role to be pinged) -> (roles)

class RoleMentionDatabase(Collection[RoleMentionConfig]):
    async def add_permitted_id(self, oid: ObjectId, role_id: int, target_id: int) -> bool:
        res = await self._col.update_one(
        {"_id": oid},
        {
            "$addToSet": {f"roles.{role_id}": target_id},
            "$setOnInsert": RoleMentionConfig(id=oid).model_dump
            (by_alias=True, exclude="roles")
        },
        #exclude = "roles" to prevent conflict for pymongo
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