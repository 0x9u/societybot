from pydantic import BaseModel, Field, ConfigDict
from .collection import Collection
from enum import StrEnum

class Permission(StrEnum):
    PERMISSION = "permission"
    RUBRIC = "rubric"
    VERIFY = "verify"
    SERVER_UTILS = "server_utils"
        
    # society
    ACCOUNTING = "accounting"
    EVENT = "event"
    # role for final say to things (e.g. committing to ledger)
    EXEC = "exec"

class WelcomeMsg(BaseModel):
    channel_id : int
    title : str
    content : str
    thumbnail_url: str | None = None
    image_url : str | None = None

class MiscConfig(BaseModel):
    model_config = ConfigDict(from_attributes=True, extra="forbid", populate_by_name=True)
    id: int = Field(alias="_id")
    permissions : dict[str, list[Permission]] = Field(default_factory=dict)
    roles : dict[str, list[int]] = Field(default_factory=dict) # (role to be pinged) -> (roles)
    welcome_msg : WelcomeMsg | None = None

class MiscDatabase(Collection[MiscConfig]):
    async def add_permission_to_role(self, oid: int, role_id: int, permission: Permission) -> bool:
        res = await self._col.update_one(
            {"_id": oid},
            {
                "$addToSet": {f"permissions.{role_id}":  permission.value},
                "$setOnInsert": MiscConfig(_id=oid).model_dump(by_alias=True, exclude={"permissions"})
            },
            upsert=True
        )
        
        return res.modified_count > 0
    
    async def remove_permission_from_role(self, oid: int, role_id: int, permission: Permission) -> bool:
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
    
    async def cull_permissions_from_role(self, oid: int, role_id: int):
        await self._col.update_one(
            {"_id": oid},
            {"$unset" : {f"permissions.{role_id}": ""}}
        )
    
    async def add_permitted_role_id(self, oid: int, role_id: int, target_id: int) -> bool:
        res = await self._col.update_one(
        {"_id": oid},
        {
            "$addToSet": {f"roles.{role_id}": target_id},
            "$setOnInsert": MiscConfig(_id=oid).model_dump
            (by_alias=True, exclude={"roles"})
        },
        #exclude = "roles" to prevent conflict for pymongo
        upsert=True
    )
        return res.modified_count > 0

    async def remove_permitted_role_id(self, oid: int, role_id: int, target_id: int) -> bool:
        async with await self._client.start_session() as session:
            session.start_transaction()
            try:
                res = await self._col.update_one(
                    {"_id": oid},
                    {"$pull": {f"roles.{role_id}": target_id}},
                    session=session
                )

                modified = res.modified_count > 0

                if modified:
                    # removes roles array if empty
                    await self._col.update_one(
                        {"_id": oid, f"roles.{role_id}": {"$size": 0}},
                        {"$unset": {f"roles.{role_id}": ""}},
                        session=session
                    )
            except Exception:
                await session.abort_transaction()
                raise
            else:
                await session.commit_transaction()
                return modified

    async def delete_role_config(self, oid: int, role_id: int) -> bool:
        res = await self._col.update_one(
            {"_id": oid},
            {"$unset": {f"roles.{role_id}": ""}}
        )
        return res.modified_count > 0

    async def set_welcome_msg(self, oid: int, welcome_msg: WelcomeMsg) -> bool:
        res = await self._col.update_one(
            {"_id" : oid},
            {
                "$set": {
                    "welcome_msg" : welcome_msg.model_dump()
                },
                "$setOnInsert" : MiscConfig(_id=oid).model_dump(by_alias=True, exclude={"welcome_msg"})
            },
            upsert=True
        )
        
        return res.modified_count > 0
