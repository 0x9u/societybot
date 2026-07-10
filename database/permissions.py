from pydantic import BaseModel, Field, ConfigDict
from .collection import Collection
from enum import StrEnum

from bson import ObjectId

class Permission(StrEnum):
    PERMISSION = "permission"
    RUBRIC = "rubric"
    VERIFY = "verify"
    ROLE_MENTION = "manage_roles"
    
    # society
    ACCOUNTING = "accounting"
    EVENT = "event"
    # role for final say to things (e.g. committing to ledger)
    EXEC = "exec"

class PermissionConfig(BaseModel):
    model_config = ConfigDict(from_attributes=True, extra="forbid", populate_by_name=True)
    id: int = Field(alias="_id")
    permissions : dict[str, list[Permission]] = Field(default_factory=dict)

class PermissionDatabase(Collection[PermissionConfig]):
    async def add_permission_to_role(self, oid: ObjectId, role_id: int, permission: Permission) -> bool:
        res = await self._col.update_one(
            {"_id": oid},
            {
                "$addToSet": {f"permissions.{role_id}":  permission.value},
                "$setOnInsert": PermissionConfig(id=oid).model_dump(by_alias=True, exclude="permissions")
            },
            upsert=True
        )
        
        return res.modified_count > 0
    
    async def remove_permission_from_role(self, oid: ObjectId, role_id: int, permission: Permission) -> bool:
        async with await self._client.start_session() as session:
            session.start_transaction()
            try:
                res = await self._col.update_one(
                    {"_id": oid},
                    {"$pull": {f"permissions.{role_id}": permission.value}},
                    session=session
                )

                modified = res.modified_count > 0

                if modified:
                    # removes roles array if empty
                    await self._col.update_one(
                        {"_id": oid, f"permissions.{role_id}": {"$size": 0}},
                        {"$unset": {f"permissions.{role_id}": ""}},
                        session=session
                    )
            except Exception:
                await session.abort_transaction()
                raise
            else:
                await session.commit_transaction()
                return modified
    
    async def cull_permissions_from_role(self, oid: ObjectId, role_id: int):
        await self._col.update_one(
            {"_id": oid},
            {"$unset" : {f"permissions.{role_id}": ""}}
        )
